(() => {
  'use strict';
  const initial = new URLSearchParams(location.search);
  if (initial.get('view') !== 'ai_cuts') return;
  const $ = id => document.getElementById(id);
  const enc = value => String(value ?? '').replace(/[&<>"']/g, c =>
    ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const names = {x:'X', fb:'Facebook', ai:'Mobo · AI 制作', dw:'DramaWave · AI 制作', other:'Mobo · 推荐剧爆款发布', all:'全部平台',
    en:'英语', ja:'日语', es:'西语', fr:'法语', pt:'葡语', ko:'韩语', id:'印尼语', de:'德语',
    ar:'阿语', it:'意大利语', th:'泰语', ru:'俄语', tr:'土耳其语', unknown:'语种待确认'};
  const dimensions = {material:'素材',product:'产品',day:'发布日期',product_day:'产品 × 发布日期',
    platform:'平台',lang:'语种',batch:'制作批次',story:'剧目'};
  const grouped = group => ['product','day','product_day'].includes(group);
  const productName = r => r.product || '产品待确认';
  function groupOrder(a,b,descending=Boolean(a.day)) {
    const sign=descending?-1:1;
    const product=productName(a).localeCompare(productName(b),'zh-CN');
    return a.day ? sign*a.day.localeCompare(b.day)||product : sign*product;
  }
  const fmt = (v,k) => v == null ? '—' : Number(v).toLocaleString('zh-CN', {
    minimumFractionDigits:k, maximumFractionDigits:k});
  const stamp = s => s ? new Date(s).toLocaleString('zh-CN', {timeZone:'Asia/Shanghai',
    month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}) : '待同步';
  const options = rows => rows.map(([k,v]) => `<option value="${enc(k)}">${enc(v)}</option>`).join('');
  const main = document.querySelector('main');
  const head = main.querySelector('.topbar');
  main.replaceChildren(head);
  main.classList.add('cut-report');
  document.title = 'AI 素材社媒效果 · 数据报表';
  head.querySelector('h1').textContent = 'AI 素材社媒效果';
  head.querySelector('p').textContent = 'Mobo 与 DramaWave · 已核验的 AI 剪辑发布效果';
  const jump = $('aiCutTab');
  jump.href = '/x-material-effects.html';
  jump.textContent = '社媒素材效果';
  main.insertAdjacentHTML('beforeend', `
    <div class="cut-mode-bar">
      <div id="cutMode" role="group" aria-label="查看方式">
        <button type="button" data-mode="quality">质量诊断</button>
        <button type="button" data-mode="report">发布数据与明细</button>
      </div>
      <label id="cutCatalog">产品范围
        <select name="catalog" form="cutForm">
          <option value="all">全部产品</option><option value="moboreels">Mobo</option><option value="dramawave">DramaWave</option>
        </select>
      </label>
      <span id="cutModeHint"></span>
    </div>
    <form id="cutForm" class="analytics-panel filter-panel effects-filters" aria-label="筛选与分组">
      <fieldset class="cut-dates"><legend>发布日期（北京时间）</legend>
        <input type="date" name="start" aria-label="发布开始日期" required><span>至</span>
        <input type="date" name="end" aria-label="发布结束日期" required>
      </fieldset>
      <div id="cutDays" class="date-shortcuts" role="group" aria-label="快捷日期">
        <button type="button" data-span="1">今日</button><button type="button" data-span="-1">昨日</button>
        <button type="button" data-span="7">近 7 天</button><button type="button" data-span="30">近 30 天</button>
      </div>
      <label>发布平台<select name="platform">${options(['all','x','fb'].map(k=>[k,names[k]]))}</select></label>
      <label>语种<select name="lang"><option value="">全部语种</option></select></label>
      <label>AI 制作批次<select name="batch"><option value="">全部批次</option></select></label>
      <label>观察期<select name="age"><option value="0">发布至今</option><option value="1">发布首日</option>
        <option value="3">前 3 个自然日</option><option value="7">前 7 个自然日</option></select></label>
      <label class="cut-match">同期对照范围<select name="match"></select></label>
      <label id="cutGroup">统计分组<select name="group">${options(Object.entries(dimensions))}</select></label>
      <div class="cut-actions">
        <button type="button" class="btn btn-secondary" id="cutReset">重置</button>
        <button class="btn btn-primary" type="submit">查询</button>
      </div>
    </form>
    <p id="cutStatus" class="analytics-message" role="status" aria-live="polite">正在读取已核验的发布记录…</p>
    <div id="cutData" class="report-content" hidden>
      <div class="scope-strip"><span id="cutScope"></span><span id="cutTime"></span></div>
      <div id="qualityPanel" hidden></div>
      <div id="publishedPanel" class="report-content" hidden>
      <section class="kpi-grid" id="cutSummary" aria-label="AI 制作核心指标"></section>
      <section class="analytics-panel cut-overview" aria-labelledby="cutCompareTitle">
        <div class="chart-heading"><h2 id="cutCompareTitle">同期对比</h2>
          <div id="cutBreakdown" class="date-shortcuts" role="group" aria-label="同期对比分组">
            <button type="button" data-group="material" title="汇总对比与素材明细">汇总</button>
            <button type="button" data-group="product">按产品</button>
            <button type="button" data-group="day">按日期</button>
            <button type="button" data-group="product_day">产品 × 日期</button>
          </div>
          <span id="cutFresh"></span>
        </div>
        <div class="analytics-table-scroll" tabindex="0" aria-label="同期对比表">
          <table class="analytics-table" id="cutOverview"></table>
          <table class="analytics-table" id="cutByMetric"></table>
        </div>
        <div class="cut-foot"><p id="cutExclusions"></p>
          <details><summary>统计口径与数据覆盖</summary>
            <ul><li>按本机构 Mobo 社媒短剧库的发布短链和 X、Facebook 成功回执核验。按平台和帖子 ID 去重，素材按正式素材 ID 跨平台去重。AI 制作来自已核验的 Codex 剪辑批次。对照仅含发起批次当天在 MoboReels 社媒推荐榜、通过「爆款剧发布」成功发布的其他素材。同一资源 ID 的不同语种按同一部剧核对，AI 素材只计入 AI 组。</li>
            <li>DramaWave 仅计 AI 剪辑正式入库记录与 X、Facebook 成功发布记录一致的帖子，含已核验的历史批次和每日二剪。按北京时间发布日统计。浏览、点赞、评论取自社媒素材效果，收入取自该报表的 UTC 收入日期，按发布所在 UTC 日起算。未匹配、未覆盖的收入留空，不拆分充值及广告。</li>
            <li>产品分组保留 Mobo 素材产品，DramaWave 独立显示。各组分别去重，同一素材或账号跨日出现时，合计按整个筛选期去重。相对差异和严格对照只用于 Mobo，DramaWave 不参与配对。</li>
            <li>按发布时间筛选，观察期从发布当天开始。固定天数只纳入观察期已结束的帖子，Mobo 还要求订单、广告已同步。Mobo 严格对照仅保留两组均有发布的组合，按实际帖子计数，未作等权抽样。</li>
            <li>浏览、赞、评论取平台最近一次累计采样，固定观察期取末日最后一次采样。缺样不补零。X 与 Facebook 的浏览定义不同，建议分平台对比。有效点击排除自动流量，按短链计次。</li>
            <li>金额为美元。Mobo 净充值为充值减退款，收入合计为净充值加广告收入，只取两者共同同步的已结束日期。充值单与净充值可比收入合计更早更新。订单和广告沿用 Mobo 来源日期，来源未明示时区。</li>
            <li>推广码、剧目和推广人需唯一对应发布短链。共用或归属不明的金额不分摊。均值只计有数据的帖子或素材。灰色数字表示有数据的帖子数 / 总帖数，素材均收按素材数计算。缺失显示为 —，真实零值照常显示。</li>
            <li id="cutSync"></li></ul>
          </details>
        </div>
      </section>
      <section class="analytics-panel cut-details" aria-labelledby="cutDetailTitle">
        <div class="chart-heading"><h2 id="cutDetailTitle">素材明细</h2>
          <div id="cutKind" class="date-shortcuts" role="group" aria-label="对比组"><button type="button" data-kind="ai">AI 制作</button>
            <button type="button" data-kind="other">推荐剧 · 爆款剧发布</button><button type="button" data-kind="both">全部</button></div>
          <div class="report-search"><input type="search" id="cutSearch" aria-label="筛选明细" placeholder="素材 ID、剧名或批次"></div>
          <button class="btn btn-secondary btn-sm" id="cutExport" type="button">导出明细 CSV</button>
        </div>
        <div class="analytics-table-scroll" tabindex="0" aria-label="效果明细表">
          <table class="analytics-table" id="cutTable"></table>
        </div>
        <div class="report-pagination"><span id="cutCount" aria-live="polite"></span><div>
          <button class="btn btn-secondary btn-sm" id="cutPrev" type="button">上一页</button>
          <button class="btn btn-secondary btn-sm" id="cutNext" type="button">下一页</button>
        </div></div>
      </section>
      </div>
    </div>`);
  const form = $('cutForm');
  const ctrl = form.elements;
  const state = {rows:[],page:1,size:25,sort:'revenue',desc:true,kind:'ai',data:null,request:0,mode:''};
  const modes = {
    quality: {
      age:'1', match:'near', hint:'仅 Mobo · 同日、同平台、同语种配对，按 AI 素材等权比较',
      choices:[['near','同账号或主页 · 发布时间相差 ≤ 2 小时'],['account','同账号或主页 · 不限时差'],['story','同剧目 · 不限账号和时差']],
    },
    report: {
      age:'0', match:'period', hint:'Mobo 与推荐剧对照，DramaWave 单列已核验的 AI 帖',
      choices:[['period','同一发布日期范围'],['matched','同日、同平台、同语种'],['story','同日、同平台、同语种、同剧']],
    },
  };
  function selectMode(mode) {
    if (state.mode) {
      modes[state.mode].age=ctrl.age.value;
      modes[state.mode].match=ctrl.match.value;
    }
    state.mode=mode;
    const quality=mode==='quality', spec=modes[mode];
    for(const b of $('cutMode').querySelectorAll('button')) b.setAttribute('aria-pressed',String(b.dataset.mode===mode));
    $('cutModeHint').textContent=spec.hint;
    form.classList.toggle('is-quality',quality);
    $('cutGroup').hidden=ctrl.group.disabled=quality;
    $('cutCatalog').hidden=ctrl.catalog.disabled=quality;
    ctrl.match.disabled=false;
    ctrl.age.options[0].hidden=ctrl.age.options[0].disabled=quality;
    ctrl.age.value=spec.age;
    ctrl.match.innerHTML=options(spec.choices);
    ctrl.match.value=spec.match;
  }
  const labels = {materials:'素材数', posts:'帖子数', accounts:'账号数',views:'浏览量', views_per_post:'帖均浏览',
    clicks:'有效点击', orders:'充值单', refunds:'退款单', net:'净充值', ads:'广告收入', revenue:'收入合计',
    revenue_per_post:'帖均收入', revenue_per_material:'素材均收', likes:'点赞', comments:'评论'};
  const brief = ['materials','posts','views','views_per_post','clicks','orders','revenue','revenue_per_post','revenue_per_material'];
  const full = ['materials','posts','views','views_per_post','clicks','orders','net','ads','revenue',
    'revenue_per_post','revenue_per_material','accounts','likes','comments','refunds'];
  const numeric = (k,v) => {
    if (v == null) return '—';
    if (['revenue','ads','net','revenue_per_post','revenue_per_material'].includes(k)) {
      return '$'+fmt(v,(Math.abs(+v)>0 && Math.abs(+v)<0.01) || k.startsWith('revenue_per') ? 4 : 2);
    }
    return fmt(v,k==='views_per_post'?1:0);
  };
  function cell(r,k) {
    if (r.catalog==='dramawave' && ['clicks','orders','refunds','net','ads'].includes(k)) {
      return '<td aria-label="此指标暂无同口径数据"></td>';
    }
    const n = r.coverage[k==='views_per_post'?'views':k==='revenue_per_post'?'revenue':k];
    const count = k==='revenue_per_material'?r.earning_materials:n;
    const total = k==='revenue_per_material'?r.materials:r.posts;
    const coverage = count!=null && count<total ? `<small>${count} / ${total}</small>` : '';
    return `<td class="${r[k]==null?'cut-null':k==='revenue'?'cut-sum':''}">${numeric(k,r[k])}${coverage}</td>`;
  }
  function summary(d) {
    const ai = d.total_ai;
    const coverage = k => ai.posts ? `覆盖 ${fmt(ai.coverage[k],0)} / ${fmt(ai.posts,0)} 帖` : '暂无已核验帖子';
    const cards = [
      ['AI 收入合计', 'revenue', coverage('revenue')],
      ['AI 素材数', 'materials', `统计范围内 ${fmt(ai.posts,0)} 帖`],
      d.show_mobo ? ['AI 有效点击', 'clicks', coverage('clicks')] : ['AI 浏览量','views',coverage('views')],
      d.show_mobo ? ['AI 充值单', 'orders', coverage('orders')] : ['AI 点赞','likes',coverage('likes')],
    ];
    $('cutSummary').innerHTML = cards.map(([name, key, hint]) =>
      `<div class="kpi-card"><span class="kpi-label">${name}</span>
        <strong class="kpi-value">${numeric(key, ai[key])}</strong>
        <span class="kpi-hint">${hint}</span></div>`).join('');
  }
  function delta(a,b,k) {
    if (!['views_per_post','revenue_per_post','revenue_per_material'].includes(k) || a[k]==null || !(b[k]>0)) return '';
    const v=(a[k]/b[k]-1)*100;
    return `<span class="${v>=0?'cut-up':'cut-down'}">${v>0?'+':''}${fmt(v,1)}%</span>`;
  }
  function comparisonRows({ai,other,dw},columns,group) {
    const pairs=Object.entries({ai,other,dw}).filter(([,r])=>r?.posts);
    if (!pairs.length) return '';
    const diff=ai?.posts && other?.posts;
    const key=group ? `<th scope="rowgroup" rowspan="${pairs.length+(diff?1:0)}">${groupLabel(pairs[0][1])}</th>` : '';
    const rows=pairs.map(([k,item],i)=>`<tr class="cut-${k}">${i===0?key:''}<th scope="row"><i></i>${names[k]}</th>${columns.map(f=>cell(item,f)).join('')}</tr>`);
    if (diff) rows.splice(2,0,`<tr class="cut-delta"><th scope="row">Mobo AI 相对差异</th>${columns.map(k=>`<td>${delta(ai,other,k)}</td>`).join('')}</tr>`);
    return `<tbody>${rows.join('')}</tbody>`;
  }
  const cohort = r => r.catalog==='dramawave'?'dw':r.kind;
  function dwThrough(d,platforms) {
    const dates=platforms.map(k=>d.dw_through[k]);
    return dates.every(Boolean) ? dates.sort()[0] : '';
  }
  function compare(d) {
    const a=d.summary.ai, b=d.summary.other;
    summary(d);
    const split=grouped(d.group);
    const tab=split?d.group:'material';
    for (const button of $('cutBreakdown').querySelectorAll('button')) {
      button.setAttribute('aria-pressed',String(button.dataset.group===tab));
    }
    const table=$('cutOverview');
    table.classList.toggle('cut-grouped',split);
    table.classList.toggle('cut-multi',d.show_dw);
    $('cutCompareTitle').textContent=d.show_mobo?'同期对比':'DramaWave 发布效果';
    $('cutKind').hidden=!d.show_mobo;
    if (!d.show_mobo) state.kind='both';
    const columns=d.show_mobo?brief:brief.map(k=>({clicks:'likes',orders:'comments'})[k]||k);
    table.parentElement.scrollTop=0;
    table.parentElement.scrollLeft=0;
    const groups=new Map();
    if (split) {
      for (const item of [...d.items].sort(groupOrder)) {
        if (!groups.has(item.key)) groups.set(item.key,{});
        groups.get(item.key)[cohort(item)]=item;
      }
    }
    const body=split ? [...groups.values()].map(pair=>comparisonRows(pair,columns,d.group)).join('') : comparisonRows(d.summary,columns);
    table.innerHTML = `<thead><tr>${split?`<th scope="col">${dimensions[d.group]}</th>`:''}<th scope="col">统计组</th>${columns.map(k=>`<th scope="col">${labels[k]}</th>`).join('')}</tr></thead>
      ${body||`<tbody><tr><td colspan="${columns.length+(split?2:1)}">当前条件下暂无已核验帖子。</td></tr></tbody>`}`;
    // Keep the compact metric layout for the ungrouped mobile summary.
    $('cutByMetric').innerHTML = split || d.show_dw ? '' : `<thead><tr><th scope="col">指标</th><th scope="col">AI 制作</th>
      <th scope="col">推荐剧<br>爆款剧发布</th><th scope="col">相对差异</th></tr></thead>
      <tbody>${brief.map(k=>`<tr><th scope="row">${labels[k]}</th>${cell(a,k)}${cell(b,k)}<td>${delta(a,b,k)||'—'}</td></tr>`).join('')}</tbody>`;
    const count=`AI 已发布 ${d.released} 条素材${d.batch_size==null?'':' / 该批入库 '+d.batch_size+' 条'}`;
    $('cutFresh').textContent = d.show_mobo ? `${count} · Mobo 订单${d.orders_through?'至 '+d.orders_through:'待同步'} · 广告${d.ads_through?'至 '+d.ads_through:'待同步'}` : count;
    const notes=[];
    if (d.show_mobo && !b.posts) notes.push('当前条件下暂无符合要求的推荐剧爆款发布对照');
    if (d.pending) notes.push(`${d.pending} 帖观察期或同步尚未完成`);
    if (d.unpaired) notes.push(`${d.unpaired} 帖缺少同组对照，未纳入`);
    if (a.shared+b.shared) notes.push(`${a.shared+b.shared} 帖共用推广归属，收入未分摊`);
    if (d.shared_amount!=null) notes.push(`相关共用推广码合计 ${numeric('revenue',d.shared_amount)}，含筛选范围外可能来源，未计入两组`);
    if (d.ambiguous) notes.push(`Mobo 全库 ${d.ambiguous} 条归属冲突已排除`);
    $('cutExclusions').textContent=notes.join('。');
    const sync=[];
    if (d.show_mobo) sync.push(`Mobo 采样更新于 X ${stamp(d.metrics.x)}、Facebook ${stamp(d.metrics.fb)}，收入读取于 ${stamp(d.financial)}`);
    if (d.show_dw) sync.push(`DramaWave 采样更新于 X ${stamp(d.dw_metrics.x)}、Facebook ${stamp(d.dw_metrics.fb)}`);
    $('cutSync').textContent=sync.join('。')+'。以上更新时间均为北京时间。';
    $('cutDetailTitle').textContent = dimensions[d.group]+'明细';
    $('cutSearch').placeholder = split ? '搜索'+dimensions[d.group].replace(' × ','或') : '素材 ID、剧名或批次';
  }

  const heading = r => Object.hasOwn(r,'product') ? [productName(r),r.day].filter(Boolean).join(' · ') :
    r.title || (Object.hasOwn(names,r.key) ? names[r.key] : null) || r.key || names[r.kind];
  const groupLabel = r => r.day && Object.hasOwn(r,'product') ?
    `${enc(productName(r))}<small>${enc(r.day)}</small>` : enc(heading(r));
  const desc = r => [r.title?'ID '+r.key:'',names[cohort(r)],r.batch,r.title?names[r.lang]||r.lang:'',r.platforms.map(k=>names[k]).join(' / ')].filter(Boolean).join(' · ');
  function detail() {
    const d=state.data;
    if (!d) return;
    $('cutTable').classList.toggle('cut-grouped',grouped(d.group));
    const word=$('cutSearch').value.trim().toLowerCase();
    const columns=['revenue',...full.filter(k=>k!=='revenue'&&(d.group!=='material'||k!=='materials'))];
    const rows=d.items.filter(r=>(state.kind==='both'||r.kind===state.kind)
      && [r.key,r.story,r.batch,heading(r),desc(r)].join(' ').toLowerCase().includes(word));
    const field=state.sort;
    rows.sort((a,b)=>{
      if (a[field]==null || b[field]==null) return Number(a[field]==null)-Number(b[field]==null);
      if (field==='key' && grouped(d.group)) {
        return groupOrder(a,b,state.desc) || a.kind.localeCompare(b.kind);
      }
      const delta = field==='key'?a.key.localeCompare(b.key,'zh-CN'):(+a[field])-(+b[field]);
      return (state.desc?-1:1)*delta || (b.posts-a.posts) || a.key.localeCompare(b.key);
    });
    state.rows=rows;
    const pages=Math.max(1,Math.ceil(rows.length/state.size));
    state.page=Math.min(pages,Math.max(1,state.page));
    const part=rows.slice((state.page-1)*state.size,state.page*state.size);
    const th = k=>`<th scope="col" aria-sort="${field===k?(state.desc?'descending':'ascending'):'none'}">
      <button type="button" data-sort="${k}">${labels[k]||dimensions[d.group]}</button></th>`;
    const body=part.map(r=>`<tr class="cut-${cohort(r)}">
      <th scope="row"><span title="${enc(heading(r))}"><i></i>${groupLabel(r)}</span>
      <small title="${enc(desc(r))}">${enc(desc(r))}</small></th>${columns.map(k=>cell(r,k)).join('')}</tr>`).join('');
    const empty=word?'明细中没有匹配结果':d.pending?'暂无完整观察期数据，可切换到「发布至今」查看进度。':
      d.unpaired?'暂无符合严格对照条件的帖子，可放宽对照范围。':'当前条件下暂无已核验帖子。';
    $('cutTable').innerHTML=`<thead><tr>${['key',...columns].map(th).join('')}</tr></thead>
      <tbody>${body||`<tr><td class="cut-empty" colspan="${columns.length+1}"><span>${empty}</span></td></tr>`}</tbody>`;
    $('cutTable').parentElement.scrollTop=0;
    $('cutCount').textContent=`共 ${rows.length} 行 · 第 ${state.page} / ${pages} 页`;
    $('cutPrev').disabled=state.page<=1;
    $('cutNext').disabled=state.page>=pages;
    $('cutExport').disabled=!rows.length;
    for (const b of $('cutKind').querySelectorAll('button')) b.setAttribute('aria-pressed',String(b.dataset.kind===state.kind));
  }
  function download() {
    const d=state.data;
    if (!d||!state.rows.length) return;
    const meta=['发布筛选开始','发布筛选结束','观察期','对照范围','筛选平台','筛选语种','筛选批次','更新于','收入合计截至'];
    const fields=['platform','lang','batch','age','match'].reduce((o,k)=>{
      o[k]=[...ctrl[k].options].find(v=>v.value===String(d[k]))?.text||d[k]; return o;
    },{});
    const scope=r=>{
      const dw=r.catalog==='dramawave';
      const end=dw?dwThrough(d,r.platforms):d.joint_through;
      return [d.start,d.end,fields.age,dw?'不参与对照':fields.match,fields.platform,fields.lang,fields.batch,d.created,
        end && dw ? end+' UTC' : end, dw?'DramaWave':'Mobo'];
    };
    const keys=d.group==='product_day'?['产品','发布日期']:grouped(d.group)?[dimensions[d.group]]:[dimensions[d.group]+'键','名称','剧目ID','语种','批次'];
    const values=r=>d.group==='product_day'?[productName(r),r.day]:grouped(d.group)?[heading(r)]:[r.key,heading(r),r.story,r.lang,r.batch];
    const table=[[...meta,'所属产品','统计组',...keys,'涉及平台',
      ...full.map(k=>labels[k]),'有浏览帖数','有点击统计帖数','有订单统计帖数','有收入统计帖数','有收入统计素材数','共用推广帖数']];
    for (const r of state.rows) table.push([...scope(r),names[cohort(r)],...values(r),
      r.platforms.map(k=>names[k]).join(' / '), ...full.map(k=>r[k]),r.coverage.views,r.coverage.clicks,
      r.coverage.orders,r.coverage.revenue,r.earning_materials,r.catalog==='dramawave'?null:r.shared]);
    const csv=v=>{
      let s=String(v??'');
      if (/^\s*[=+@-]/.test(s)&&!/^[-+]?[0-9]+(\.[0-9]+)?$/.test(s)) s="'"+s;
      return '"'+s.replace(/"/g,'""')+'"';
    };
    const url=URL.createObjectURL(new Blob(['\ufeff',table.map(line=>line.map(csv).join(',')).join('\r\n')],{type:'text/csv;charset=utf-8'}));
    const a=document.createElement('a');
    a.href=url; a.download=`AI素材社媒效果_${d.start}_${d.end}_${dimensions[d.group]}.csv`; a.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  function message(text,tone=''){
    $('cutStatus').textContent=text;
    $('cutStatus').className='analytics-message '+tone;
  }
  const day=(base,ago)=>new Date(Date.parse(base+'T00:00:00Z')-ago*86400000).toISOString().slice(0,10);
  const today=()=>new Date(Date.now()+8*3600000).toISOString().slice(0,10);
  function preset(n) {
    const base=state.data?.maximum || today();
    ctrl.start.value=day(base,n<0?1:n-1); ctrl.end.value=day(base,n<0?1:0);
  }
  async function load(params) {
    const version=++state.request;
    const quality=state.mode==='quality';
    params.set('mode',state.mode);
    params.set('view','ai_cuts');
    $('cutData').hidden=true;
    message('正在读取已核验的发布记录…');
    try {
      const r=await fetch('/api/x-material-effects?'+params,{cache:'no-store',credentials:'same-origin'});
      if (r.status===401) throw Error('请先登录后台查看报表。');
      if (r.status===403) throw Error('需要社媒素材效果和 Moboreels 收益报表两项权限。');
      if (r.status===400) throw Error('请检查筛选条件。支持最近 31 天的发布日期，或点重置恢复默认设置。');
      if (!r.ok) throw Error('报表暂时无法读取，请稍后刷新。');
      const d=await r.json();
      if(version!==state.request) return;
      if(d.control_scope!=='recommended_drama_hit' || (quality ? !d.quality : !d.total_ai)) throw Error('数据正在更新，请稍后刷新。');
      if (!quality && d.group!==state.data?.group) {
        if (grouped(d.group)!==grouped(state.data?.group)) state.kind=grouped(d.group)?'both':'ai';
        if (grouped(d.group)||grouped(state.data?.group)) {
          state.sort=grouped(d.group)?'key':'revenue';
          state.desc=d.group!=='product';
        }
      }
      state.data=d; state.page=1;
      ctrl.lang.innerHTML=options([['','全部语种'],...d.languages.map(k=>[k,names[k]||k])]);
      ctrl.batch.innerHTML=options([['','全部批次'],...d.batches.map(k=>[k,k])]);
      ctrl.match.disabled=false;
      for (const key of ['start','end','age','group','lang','platform','match','batch','catalog']) {
        if (!ctrl[key].disabled) ctrl[key].value=d[key];
      }
      ctrl.match.disabled=!quality && !d.show_mobo;
      if (ctrl.match.disabled) ctrl.match.value='period';
      for (const f of [ctrl.start,ctrl.end]){f.min=d.minimum; f.max=d.maximum;}
      for (const b of $('cutDays').querySelectorAll('button')){
        const n=+b.dataset.span;
        b.setAttribute('aria-pressed',String(d.start===day(d.maximum,n<0?1:n-1)&&d.end===day(d.maximum,n<0?1:0)));
      }
      const live=new URLSearchParams(new FormData(form)); live.set('view','ai_cuts'); live.set('mode',state.mode);
      history.replaceState(null,'',location.pathname+'?'+live);
      $('qualityPanel').hidden=!quality;
      $('publishedPanel').hidden=quality;
      const scope=d.scope==='self'?'本人推广':'机构全部';
      const sources=[scope,names[d.platform],'美元'];
      if (quality || d.show_mobo) sources.push(d.joint_through ? 'Mobo 收入截至 '+d.joint_through : 'Mobo 收入暂无共同完整日');
      if (d.show_dw) {
        const through=dwThrough(d,d.platform==='all'?['x','fb']:[d.platform]);
        sources.push(through?'DramaWave 收入截至 '+through+'（UTC）':'DramaWave 收入待同步');
      }
      $('cutScope').textContent=sources.join(' · ');
      $('cutTime').textContent = '更新于 '+stamp(d.created)+'（北京时间）';
      if (quality) {
        if (!window.AiCutQuality) throw Error('质量诊断加载失败，请刷新页面或切换到发布数据。');
        window.AiCutQuality.render($('qualityPanel'),d,{enc,names,fmt});
      } else {
        $('cutModeHint').textContent=d.show_dw ? 'DramaWave 单列 AI 帖，点击、充值及广告拆分暂无同口径数据' : '仅与 Mobo 推荐榜中通过「爆款剧发布」发出的素材对比';
        if(d.group==='material'&&state.sort==='materials')state.sort='revenue';
        $('cutSearch').value='';
        compare(d); detail();
      }
      const warnings=[];
      if (d.dw_issues?.length) warnings.push('部分 DramaWave 入库、发布归属或指标待核对，仅显示已核验数据');
      if(d.unresolved_controls) warnings.push('部分榜单或发布记录待核对，相关帖子未计入对照');
      if(d.stale) warnings.push('快照更新延迟，请核对时间');
      if(d.delayed) warnings.push('财务数据同步延迟');
      if(d.scope==='self') warnings.push('仅显示本人可查看的推广数据');
      message(warnings.join(' · '),d.stale||d.delayed||d.unresolved_controls||d.dw_issues?.length?'warning':'');
      $('cutData').hidden=false;
    } catch(e) {
      if(version===state.request) message(e.message,'error');
    }
  }
  function apply() {
    if(!form.reportValidity()) return;
    if(ctrl.end.value<ctrl.start.value) {message('结束日期不能早于开始日期。','error');return;}
    void load(new URLSearchParams(new FormData(form)));
  }
  form.onsubmit=e=>{e.preventDefault();apply();};
  ctrl.catalog.onchange=()=>{
    ctrl.lang.value=ctrl.batch.value='';
    ctrl.match.disabled=false;
    if (ctrl.catalog.value==='dramawave') ctrl.match.value='period';
    state.kind=grouped(ctrl.group.value)?'both':'ai';
    apply();
  };
  $('cutMode').onclick=e=>{
    const mode=e.target.dataset.mode;
    if(!mode || mode===state.mode) return;
    if (ctrl.catalog.value!=='moboreels') ctrl.lang.value=ctrl.batch.value='';
    selectMode(mode);
    if (ctrl.start.value && ctrl.end.value) apply();
    else void load(new URLSearchParams());
  };
  form.onchange=e=>{
    if(e.target.tagName==='SELECT') apply();
    else {
      state.request++;
      $('cutData').hidden=true;
      for (const button of $('cutDays').querySelectorAll('button')) button.setAttribute('aria-pressed','false');
      message('日期已修改，点击查询更新报表。');
    }
  };
  $('cutReset').onclick=()=>{state.kind='ai';state.sort='revenue';state.desc=true;void load(new URLSearchParams());};
  $('cutDays').onclick=e=>{if(e.target.dataset.span){preset(+e.target.dataset.span);apply();}};
  $('cutBreakdown').onclick=e=>{
    if (!e.target.dataset.group || e.target.getAttribute('aria-pressed')==='true') return;
    ctrl.group.value=e.target.dataset.group;
    apply();
  };
  $('cutKind').onclick=e=>{if(e.target.dataset.kind){state.kind=e.target.dataset.kind;state.page=1;detail();}};
  $('cutTable').onclick=e=>{
    const k=e.target.dataset.sort;
    if(k){
      state.desc=state.sort!==k||!state.desc;state.sort=k;state.page=1;detail();
      $('cutTable').querySelector(`[data-sort="${k}"]`).focus({preventScroll:true});
    }
  };
  $('cutSearch').oninput=()=>{state.page=1;detail();};
  $('cutExport').onclick=download;
  $('cutPrev').onclick=()=>{state.page--;detail();};
  $('cutNext').onclick=()=>{state.page++;detail();};
  async function init() {
    // Keep existing links to cumulative tables and exports on the same view.
    selectMode(initial.get('mode')==='report' || (!initial.has('mode') && (initial.has('age') || initial.has('match') || initial.has('group') || initial.has('catalog'))) ? 'report' : 'quality');
    const controls = {userCard:'#userCard',authButton:'#authButton',refreshButton:'#refreshPage'};
    let auth={};
    UiTopbar.render({...controls,auth});
    $('authButton').onclick=()=>UiTopbar.handleAuthAction({auth});
    try {
      const top=await fetch('/api/ui/topbar',{cache:'no-store',credentials:'same-origin'});
      if(!top.ok) throw Error('topbar');
      auth=await top.json();
      UiTopbar.render({...controls,auth});
      jump.hidden = !(auth.user?.is_admin || auth.user?.permissions?.x_material_effects);
      void QuickNav.render({container:'#quickNav',auth,activeKey:'aiCutEffects'}).catch(()=>{$('quickNav').textContent='导航加载失败，请刷新重试。';});
    } catch(e) { $('quickNav').textContent='暂时无法加载登录状态，请刷新重试。'; }
    const p=new URLSearchParams();
    for(const k of ['start','end','age','group','lang','platform','match','batch','catalog']) if(initial.has(k)) p.set(k,initial.get(k));
    await load(p);
  }
  void init();
})();
