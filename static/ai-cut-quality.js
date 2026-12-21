(() => {
  'use strict';
  const labels = {
    clicks:'帖均有效点击', views:'帖均浏览', click_yield:'千次浏览点击',
    interaction_yield:'千次浏览互动', revenue:'帖均收入',
  };
  const outcomes = {win:'点击领先',loss:'点击落后',tie:'点击持平',unknown:'待观察'};
  function result(item) {
    const clicks=item.metrics.clicks;
    if(!clicks) return 'unknown';
    return clicks.ai===clicks.other ? 'tie' : clicks.ai>clicks.other ? 'win' : 'loss';
  }
  function testFor(item) {
    const {views,click_yield:yieldRate,interaction_yield:engage,clicks}=item.metrics;
    if (!item.mature) return ['观察期未满','等观察期结束且订单和广告同步后，再与同组素材比较。'];
    if (!item.paired) return ['未匹配对照','当前条件下没有可比帖子，可切换到更宽的对照范围。'];
    if (!clicks) return ['缺少点击记录','先核对短链的点击覆盖，再判断引流表现。'];
    if (!views) return ['浏览采样不全','先比较帖均点击，补齐浏览采样后再定位差距。'];
    if (!yieldRate) return ['缺可比浏览量','检查平台采样和低浏览帖子，暂不评价引流效率。'];
    if (clicks.ai<clicks.other && views.ai<views.other && yieldRate.ai>=yieldRate.other)
      return ['先查触达','保留追剧卡点，同剧测试前 3 秒冲突画面和首帧字幕，比较帖均浏览。'];
    if (clicks.ai<clicks.other && yieldRate.ai<yieldRate.other)
      return views.ai<views.other
        ? ['浏览和引流偏低','先只换开场冲突，观察浏览变化。再单独测试悬念处停剪，看千次浏览点击。']
        : ['浏览未带动点击','保留开场，把停剪点移到答案揭晓前，单独测试追剧引导。'];
    if (clicks.ai>clicks.other && yieldRate.ai>yieldRate.other)
      return ['复测高点击版本','保留悬念和追剧引导，在相近时段换账号复测，跟踪第 3 天收入。'];
    if (engage && engage.ai<engage.other)
      return ['互动偏低','保留结尾，只替换开头的人物冲突，比较千次浏览赞评和点击。'];
    if (clicks.ai===0 && clicks.other===0)
      return ['都没有点击','核对短链可达性，增加可比发布样本后再评估。'];
    return ['复测稳定性','用相同剧目、相近时段复测，核对点击能否延续到第 3 天。'];
  }

  function render(root,d,{enc,names,fmt}) {
    const value=(key,v)=>{
      if(v==null) return '—';
      if(key==='revenue') return '$'+fmt(v,v!==0 && Math.abs(v)<0.01 ? 5 : 4);
      return fmt(v,2);
    };
    const gap=m=> {
      if(!m) return '—';
      if(m.other<=0) return m.ai===m.other?'持平':m.other===0?'对照为 0':'对照为负';
      const pct=(m.ai/m.other-1)*100;
      if(Math.abs(pct)<0.05) return '≈ 0%';
      return '<b class="'+(pct>0?'cut-up':'cut-down')+'">'+(pct>0?'+':'')+fmt(pct,1)+'%</b>';
    };
    const age=d.age===1?'发布首日':'前 '+d.age+' 个自然日';
    const rows=d.quality.flatMap(p=>p.items.map(item=>({...item,platform:p.platform,outcome:result(item)})));
    const counts=(list,key)=>list.filter(x=>x.outcome===key).length;
    const change=item=>item.metrics.clicks ? item.metrics.clicks.ai-item.metrics.clicks.other : null;
    const timeRule=d.match==='near'?'同账号或主页，发布时间相差不超过 2 小时':d.match==='account'?'同账号或主页，不限时差':'同一剧目，不限账号和时差';
    function sensitivity(p) {
      if(!p.alternate_clicks) return '';
      const a=p.metrics.clicks, b=p.alternate_clicks;
      const flips=a && (a.ai-a.other)*(b.ai-b.other)<0;
      const scope=d.match==='near'?'同账号不限时差':'同账号限 2 小时';
      return `<div class="aq-sensitivity${flips?' aq-reversal':''}">
        <strong>${flips?'点击对比反转':'换个时段范围看'}</strong>
        ${scope}时，${b.materials} 条可比素材的帖均点击为 AI ${fmt(b.ai,2)}，对照 ${fmt(b.other,2)}。${flips?'样本随时段变化，需同档期复测。':''}
      </div>`;
    }
    const hint=(p,items)=>{
      const {views,clicks,click_yield:rate,interaction_yield:eng}=p.metrics;
      if(!clicks) return ['暂不能判断','双方都要有可核验的点击记录。请查看样本覆盖或更换对照范围。'];
      if(clicks.materials===1) return ['仅有一条可比素材','单条结果仅供复盘，可扩大日期范围后再判断整体表现。'];
      const measured=items.filter(r=>r.metrics.clicks);
      const top=measured.reduce((a,b)=>a.metrics.clicks.total>=b.metrics.clicks.total?a:b);
      const share=clicks.total ? top.metrics.clicks.total/clicks.total : 0;
      const wins=counts(measured,'win'), losses=counts(measured,'loss');
      if(share>0.5){
        const rest=measured.filter(r=>r!==top);
        const avg=k=>rest.reduce((sum,r)=>sum+r.metrics.clicks[k],0)/rest.length;
        return ['点击集中，先验证能否复现',
          '素材 '+top.mid+' 占配对 AI 点击的 '+fmt(share*100,1)+'%。去掉它后，帖均点击 '+fmt(avg('ai'),2)+'，对照 '+fmt(avg('other'),2)+'。在其他账号复测这条的开场与卡点。'];
      }
      if(!views || !rate) return ['先补浏览样本','点击可比，浏览覆盖不足。先核对平台采样，暂不判断触达和引流效率。'];
      if(clicks.ai>clicks.other && wins<=losses) return ['平均点击较高，优势未普及','领先的素材没有超过落后的素材。先看领先条目的开头和停剪点，换同剧片段验证可复现性。'];
      if(views.ai<views.other && rate.ai>=rate.other)
        return ['先排查触达','帖均浏览落后，千次浏览点击不低。保留追剧卡点，用同剧不同开场测试前 3 秒冲突和首帧字幕。'];
      if(rate.ai<rate.other && eng && eng.ai<eng.other)
        return ['优先测试开场和卡点','千次浏览互动和点击均低于对照。先固定结尾，测试冲突前置。再固定开头，测试在答案揭晓前停剪。'];
      if(rate.ai<rate.other)
        return ['优先测试追剧引导','千次浏览点击偏低。保持开场与时段不变，只调整悬念截断位置和追剧提示，观察点击变化。'];
      if(clicks.ai>clicks.other) return ['复测领先素材','帖均点击领先。优先复测多账号仍有优势的片段，再核对前 3 天的充值和收入。'];
      return ['继续同条件复测','点击优势尚不明确。用相近时段的同剧版本复测，拆开检查开场和结尾。'];
    };
    function platform(p){
      const items=rows.filter(r=>r.platform===p.platform);
      const {clicks,revenue}=p.metrics;
      const w=counts(items,'win'),l=counts(items,'loss'),t=counts(items,'tie');
      const n=w+l+t;
      const header=`<header><h2>${names[p.platform]}</h2>
        <span>${p.paired_materials} / ${p.materials} 条 AI 素材可配对</span></header>`;
      const sample=`<div class="aq-sample">AI 共 ${p.posts} 帖 · 配对 ${p.paired} · 待观察或同步 ${p.posts-p.mature} · 未匹配 ${p.mature-p.paired}
        ${p.missing_time?'（含 '+p.missing_time+' 帖缺时间）':''}<br>
        对照 ${p.control_materials} 条素材 / ${p.control_posts} 帖${p.days.length===1?' · 仅 '+p.days[0]+' 有配对，需跨日复测':' · 涉及 '+p.days.length+' 个发布日'}</div>`;
      if(!p.paired){
        const text=!p.posts?'当前范围没有已发布的 AI 素材。':!p.mature?'观察期未结束或收入尚未同步。可选更早的发布日期或较短观察期。':
          '没有满足当前条件的对照。可调整日期或对照范围，系统不会自动放宽。';
        return `<article class="analytics-panel aq-card">${header}<p class="aq-empty">${text}</p>${sensitivity(p)}${sample}</article>`;
      }
      const [title,tip]=hint(p,items);
      const splits=[['win',w],['tie',t],['loss',l]];
      const metrics=Object.entries(labels).map(([k,name])=>{
        const m=p.metrics[k];
        return `<tr><th scope="row">${name}</th><td>${value(k,m?.ai)}</td><td>${value(k,m?.other)}</td><td>${gap(m)}</td>
          <td>${m?m.posts+' / '+m.controls:'—'}</td></tr>`;
      }).join('');
      const financial=!revenue||revenue.orders==null||revenue.other_orders==null?'缺少可归因的收入样本，暂不评价付费。':
        '可归因充值单 · AI '+revenue.orders+' 单，对照 '+revenue.other_orders+' 单。'+
        (!revenue.orders&&!revenue.other_orders?'两边都没有充值，暂不能判断付费优劣。':'为配对去重帖的实际单数，受发布量影响。');
      return `<article class="analytics-panel aq-card">
        ${header}
        <div class="aq-callout"><strong>${enc(title)}</strong><p>${enc(tip)}</p></div>
        ${n?`<div class="aq-distribution">
          <div class="aq-legend">${splits.map(([k,num])=>`<button type="button" data-result="${k}" data-platform="${p.platform}" class="aq-${k}" title="查看${names[p.platform]}${outcomes[k]}的素材">${outcomes[k]} <b>${num}</b></button>`).join('')}</div>
          <div class="aq-bar" aria-hidden="true">${splits.map(([k,num])=>`<span class="aq-${k}" style="flex:${num}"></span>`).join('')}</div>
          <p>按每条素材的帖均点击比较 · 中位数 AI ${fmt(clicks.median,2)}，对照 ${fmt(clicks.other_median,2)}</p>
        </div>`:''}
        ${sensitivity(p)}
        <div class="aq-scroll" tabindex="0" aria-label="${names[p.platform]}质量对比">
          <table class="aq-metrics"><thead><tr><th>指标</th><th>AI</th><th>对照</th><th>相对差异</th><th>帖数 AI / 对照</th></tr></thead><tbody>${metrics}</tbody></table>
        </div>
        <p class="aq-money">${revenue?'有正收入的帖子 · AI '+revenue.positive+' 帖，对照 '+revenue.other_positive+' 帖。<br>':''}${financial}</p>${sample}
      </article>`;
    }

    root.innerHTML=`
      <div class="aq-scope">
        <div><strong>${age} · ${timeRule}</strong>
          <span>对照仅含推荐榜中通过「爆款剧发布」成功发出的其他素材。点选领先或落后数量查看具体素材。</span></div>
        <details><summary>如何判断质量</summary>
          <ul>
            <li>按本机构社媒项目短链和成功发布回执核验。AI 为已核验的 Codex 剪辑批次。按批次发起当日的 MoboReels 社媒推荐榜核对剧目，资源 ID 相同的不同语种视为同一部剧。AI 素材只计入 AI 组。</li>
            <li>同平台、同语种、同一北京发布日期配对。观察期从发布当天算起，首日到当晚结束，不是完整 24 小时。只计已结束且订单和广告都同步的观察期。不同时间、账号或剧目仍可能影响结果。</li>
            <li>每帖先取匹配对照的均值，同一 AI 素材的帖子取平均，再给每条素材相同权重。点击领先、持平、落后均比较各自的帖均有效点击。对照可能复用，表内样本数和充值单按帖子去重。</li>
            <li>千次浏览点击或互动使用同组有效样本，把按上面方法加权的有效点击或赞评总数除以加权浏览再乘 1,000。只含有正浏览且相关指标齐全的帖子。平台末次采样与短链统计时间可能不同。点击按次计，不能解释为用户转化率。</li>
            <li>X 浏览为曝光，Facebook 为媒体浏览。收入为净充值与广告收入之和，共用推广码和归属不明的收入不分摊。缺失显示为 —。样本较少、仅一个发布日或集中在个别素材时，建议仅作复测线索。</li>
          </ul>
        </details>
      </div>
      <div class="aq-cards">${d.quality.map(platform).join('')}</div>
      <section class="analytics-panel aq-review" aria-labelledby="aqTitle">
        <div class="chart-heading">
          <h2 id="aqTitle">逐条复盘</h2>
          <select id="aqChannel" aria-label="复盘平台" ${d.quality.length===1?'hidden':''}><option value="">全部平台</option>${d.quality.map(p=>`<option value="${p.platform}">${names[p.platform]}</option>`).join('')}</select>
          <select id="aqVerdict" aria-label="复盘类型"><option value="">全部表现</option><optgroup label="点击表现">${Object.entries(outcomes).map(([k,v])=>`<option value="${k}">${v}</option>`).join('')}</optgroup>
            <optgroup label="按复测建议">${[...new Set(rows.map(r=>testFor(r)[0]))].map(label=>`<option value="${enc(label)}">${enc(label)}</option>`).join('')}</optgroup></select>
          <select id="aqOrder" aria-label="复盘排序"><option value="loss">点击差距从低到高</option><option value="win">点击差距从高到低</option><option value="count">配对帖数最多</option><option value="clicks">AI 帖均点击最高</option></select>
          <div class="report-search"><input type="search" id="aqSearch" aria-label="查找复盘素材" placeholder="素材 ID、剧名或批次"></div>
        </div>
        <p class="aq-intro" id="aqIntro">每行对应一个平台的一条 AI 素材。点击差距为 AI 帖均点击减去对照值。展开剧名查看对照素材，单帖结果需复测。</p>
        <div class="aq-scroll" tabindex="0" aria-label="素材复盘表">
          <table class="aq-table"><thead><tr><th>素材与对照</th><th>配对 / 已发</th><th>帖均点击<small>AI / 对照</small></th>
            <th>帖均浏览<small>AI / 对照</small></th><th>千次浏览点击<small>AI / 对照</small></th><th>下一步测试</th></tr></thead><tbody id="aqRows"></tbody></table>
        </div>
        <div class="report-pagination"><span id="aqCount" aria-live="polite"></span><div>
          <button class="btn btn-secondary" type="button" id="aqPrev">上一页</button>
          <button class="btn btn-secondary" type="button" id="aqNext">下一页</button></div></div>
      </section>`;
    const $=id=>root.querySelector('#'+id);
    let page=1;
    function row(r){
      const [label,action]=testFor(r);
      const examples=r.examples.map(ref=>`<li>${enc(ref.title)} · ID ${enc(ref.mid)}（${ref.posts} 帖）</li>`).join('');
      const sample=examples?`<p>对照共 ${r.controls} 帖，列出配对中出现较多的素材</p><ul>${examples}</ul>`:'';
      const stat=k=>{
        const m=r.metrics[k];
        return m?`<td><b>${value(k,m.ai)}</b> / ${value(k,m.other)}<small>${m.posts} 帖 / ${m.controls} 帖</small></td>`:'<td>—</td>';
      };
      return `<tr><td><details><summary>${enc(r.title||r.story)}</summary><p>剧目 ID ${enc(r.story)} · ${enc(r.batch)}</p>${sample}</details>
          <small>${names[r.platform]} · ID ${enc(r.mid)} · ${enc(names[r.lang]||r.lang)}</small></td>
        <td>${r.paired} / ${r.posts}<small class="aq-${r.outcome}">${outcomes[r.outcome]}</small></td>
        ${stat('clicks')}${stat('views')}${stat('click_yield')}
        <td><strong>${label}</strong><p>${action}</p></td></tr>`;
    }
    function review(){
      const word=$('aqSearch').value.trim().toLowerCase();
      const verdict=$('aqVerdict').value, platform=$('aqChannel').value, order=$('aqOrder').value;
      const selected=rows.filter(r=>(!platform||r.platform===platform)&&(!verdict||r.outcome===verdict||testFor(r)[0]===verdict)
        &&[r.mid,r.story,r.title,r.batch,r.lang,names[r.lang]].join(' ').toLowerCase().includes(word));
      const rank=r=>order==='count'?r.paired:order==='clicks'?r.metrics.clicks?.ai:change(r);
      selected.sort((a,b)=>{
        const x=rank(a),y=rank(b);
        if(x==null||y==null) return Number(x==null)-Number(y==null);
        return (order==='loss'?x-y:y-x)||b.paired-a.paired||a.mid.localeCompare(b.mid);
      });
      const size=15, pages=Math.max(1,Math.ceil(selected.length/size));
      page=Math.min(page,pages);
      $('aqRows').innerHTML=selected.slice((page-1)*size,page*size).map(row).join('')||
        '<tr><td colspan="6" class="aq-empty">当前范围没有匹配的 AI 素材。</td></tr>';
      $('aqCount').textContent='共 '+selected.length+' 行 · 第 '+page+' / '+pages+' 页';
      $('aqPrev').disabled=page===1;
      $('aqNext').disabled=page===pages;
      $('aqRows').closest('.aq-scroll').scrollTop=0;
    }
    const reset=()=>{page=1;review();};
    for(const id of ['aqChannel','aqVerdict','aqOrder']) $(id).onchange=reset;
    $('aqSearch').oninput=reset;
    $('aqPrev').onclick=()=>{page--;review();};
    $('aqNext').onclick=()=>{page++;review();};
    for(const button of root.querySelectorAll('[data-result]')) button.onclick=()=>{
      $('aqChannel').value=button.dataset.platform;
      $('aqVerdict').value=button.dataset.result;
      $('aqOrder').value=button.dataset.result==='win'?'win':'loss';
      $('aqSearch').value='';
      reset();
      $('aqTitle').scrollIntoView({block:'start'});
    };
    review();
  }
  window.AiCutQuality={render};
})();
