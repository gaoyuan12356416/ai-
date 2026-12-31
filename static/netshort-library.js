(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const set = (id,value) => { $(id).textContent = value; };
  const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const val = v => v == null || v === "" ? "—" : esc(v);
  const url = value => {
    try {
      const parsed = new URL(value);
      return /^https?:$/.test(parsed.protocol) && !parsed.username && !parsed.password ? parsed.href : "";
    } catch { return ""; }
  };
  const note = s => s ? `<p>${esc(s)}</p>` : "";
  const pill = (s,style="") => `<span class="pill ${style}">${esc(s)}</span>`;
  const fields = pairs => "<dl>"+pairs.map(([k,v])=>`<div><dt>${esc(k)}</dt><dd>${val(v)}</dd></div>`).join("")+"</dl>";
  const options = values => values.map(v=>`<option value="${esc(v)}">${esc(v)}</option>`).join("");
  const linkNames = {succeeded:"已生成",rejected:"创建失败",pending:"处理中",unknown:"待核对"};
  const statusOptions = {
    catalog:{"1":"已上架","0":"已下架"},links:linkNames,orders:{"2":"已支付","3":"已退款"}
  };
  const labels = {
    catalog:["短剧","语言","免费 / 总集数","上架时间","状态","操作"],
    links:["链接 ID","推广目标","渠道 / 子媒体","子账号 / 备注","创建时间","状态","操作"],
    orders:["订单号 / 剧目 ID","链接 ID","创建时间","支付金额（USD）","税后金额（USD）","状态","操作"],
    detail:["收益日期","链接 ID","广告收益（USD）"],
    campaign:["收益日期","链接 ID","归因活动","广告收益（USD）"],
    summary:["收益日期","广告收益（USD）"]
  };
  const prompts = {catalog:"剧名、短剧 ID、编号或业务 ID",links:"短剧、链接 ID、渠道、子账号或备注",orders:"订单号、链接 ID、剧目 ID 或活动",detail:"链接 ID",campaign:"链接 ID 或归因活动",effects:"剧目、链接、渠道、建链人或备注"};
  const dims={story:"剧目",day:"日期",link:"链接 ID",source:"子媒体",account:"子账号",actor:"建链人",channel:"渠道号"};
  const metrics={paid:"已支付订单",refunded:"已退款订单",paidUsd:"已支付金额",afterFeeUsd:"已支付税后",adUsd:"广告收益"};
  $("metric").innerHTML=Object.entries(metrics).map(([key,title])=>`<option value="${key}">${title}${key.endsWith("Usd")?" (USD)":""}</option>`).join("");
  labels.effects=[];
  const dimensionOptions=Object.entries(dims).map(([k,v])=>`<option value="${k}">${v}</option>`).join("");
  $("dimensions").innerHTML=[1,2,3].map(i=>`<label>分组 ${i}<select>${i>1?'<option value="">不分组</option>':""}${dimensionOptions}</select></label>`).join("");
  const boardNames={trending:"趋势榜",recommended:"推荐榜",new:"新剧榜"};
  let codeFilter="", groups=[], board="";
  const help = [
    ["oauth2/token","应用鉴权，服务端按需换取令牌。"],
    ["shortPlay/list","同步多语种短剧目录及上下架状态。"],
    ["shortPlay/info","查看剧目简介、标签和分集信息。"],
    ["shortPlay/playUrl","读取付费点之前的分集播放地址。"],
    ["material/list","按剧目和语言获取官方视频、海报与封面。"],
    ["monitorLink/create","为授权渠道创建短剧推广链接或 App 链接。"],
    ["order/list","按支付时间同步税后金额已回填的已支付和已退款订单。"],
    ["order/adSummary","查询每日广告收益总额，仅限全局权限。"],
    ["order/adDetail","查询按日、按链接汇总的广告收益，可按归因活动分组。"]
  ];
  let auth={}, status={}, kind="", page=1, args={}, rows=[], listSeq=0, modalSeq=0, statusSeq=0;
  let timer, toastTimer, posting=false, active=false, busySync=false;
  const modal=$("viewer");
  function toast(message) {
    clearTimeout(toastTimer);
    if (modal.open) {
      $("message").hidden=false;
      $("message").className="muted";
      set("message",message);
    } else {
      set("toast",message); $("toast").hidden=false;
      toastTimer=setTimeout(()=>{ $("toast").hidden=true; },3000);
    }
  }
  function problem(message=""){
    const target=modal.open?"message":"problem";
    $(target).hidden=!message; $(target).className="error"; set(target,message);
  }
  function show(title,html) {
    modalSeq++;
    $("message").hidden=true;
    set("title",title); $("content").innerHTML=html;
    if(!modal.open) modal.showModal();
    modal.scrollTop=0;
    return modalSeq;
  }
  function gate(msg) {
    saving?.abort();
    active=false;
    ++listSeq; ++statusSeq;
    clearTimeout(timer); modal.close();
    rows=[]; $("rows").replaceChildren(); $("content").replaceChildren();
    $("workspace").hidden=true; $("access").hidden=false; set("access",msg);
  }
  async function api(path,body) {
    const opts={credentials:"same-origin",cache:"no-store",redirect:"error"};
    if(body) Object.assign(opts,{method:"POST",body:JSON.stringify(body),headers:{"Content-Type":"application/json"}});
    const res=await fetch("/api/netshort/"+path,opts);
    const data=await res.json().catch(()=>null);
    if (res.status===401) {
      gate("登录已失效，请重新登录。");
      auth={authenticated:false}; renderAuth();
    }
    if (!res.ok || !data) {
      const message=data?.error || (res.status===403?"当前账号没有此操作权限。":"读取响应失败（"+res.status+"）");
      throw Object.assign(new Error(message+(data?.traceId?" · 追踪 ID "+data.traceId:"")),{status:res.status});
    }
    return data;
  }
  function recentUtcWeek(days=7){
    const now=Date.now();
    const day=ms=>new Date(ms).toISOString().slice(0,10);
    return {start:day(now-(days?days-1:1)*86400000),end:day(now-(days?0:86400000))};
  }
  const localTime = value => value && /Z$/.test(value) && Number.isFinite(Date.parse(value))
    ? new Date(value).toLocaleString("zh-CN",{hour12:false}) : value;
  function config() {
    const st=status;
    const env=st.environment;
    set("environment",!st.configured?"待配置":env==="test"?"测试环境":"正式环境");
    $("environment").className="pill "+(st.configured && env==="production"?"good":"warn");
    set("catalogStats",st.canLibrary && st.catalog ? `剧库 ${st.catalog.total} 条 · 已上架 ${st.catalog.active} 条 · ${st.catalog.languages.length} 种语言` : "");
    set("scope",st.allReports?"全部记录":st.canReport||st.canLink?"仅本人记录":"");
    const notice=!st.configured?"尚未配置 NetShort 接口。可以浏览本地数据，在线取材、同步和建链暂不可用。"
      :st.canLink && !st.channels?.length?"尚未配置推广渠道，暂不能创建链接。"
      :env==="test"?"当前使用测试环境，推广链接和收益数据仅供联调。":"";
    set("notice",notice); $("notice").hidden=!notice;
    document.querySelectorAll("[data-view]").forEach(el=>{
      el.hidden=!({catalog:st.canLibrary,links:st.canLink,orders:st.canReport,ads:st.canReport,effects:st.canReport})[el.dataset.view];
    });
    document.querySelector('[data-kind="summary"]').hidden=!st.allReports;
    const language=$("language").value;
    $("language").innerHTML='<option value="">全部语言</option>'+options(st.catalog?.languages||[]);
    if(language && st.catalog?.languages.includes(language)) $("language").value=language;
  }
  function linkEnabled(){return !!(status.canLink && status.configured && status.channels?.length);}
  function syncUI(){
    if(kind==="effects"){
      $("action").hidden=true;
      const summary=["orders","detail"].map(k=>{
        const j=status.sync?.[k], label=k==="orders"?"订单":"链接广告";
        return label+" · "+(!j?"未同步":j.state==="running"?"同步中":j.state==="failed"?"最近同步失败，显示历史记录":`最近同步 ${j.start} 至 ${j.end}`);
      });
      set("syncState",summary.join("　")); return;
    }
    const isLink=kind==="links", run=status.sync?.[kind];
    const b=$("action");
    b.hidden=isLink?!status.canLink:!status.canManage;
    b.disabled=isLink?!linkEnabled():!status.configured || run?.state==="running" || busySync;
    b.textContent=isLink?"新建推广链接":run?.state==="running"?"正在同步…":kind==="catalog"?"同步剧库":kind==="orders"?"同步订单":"同步当前报表";
    $("syncState").className=run?.state || "";
    const range=run?.start ? ` · ${run.start} 至 ${run.end}` : "";
    set("syncState",isLink?"":!run?"暂无同步记录":run.state==="running"?`同步中 · ${localTime(run.startedAt)}${range}`
      :run.state==="failed"?`上次同步失败${range} · ${run.error||"请稍后重试"}，当前展示本地数据。`
      :`最近同步 ${localTime(run.finishedAt)||"—"}${range}${run.count==null?"":" · "+run.count+" 条"}`);
  }
  async function refreshStatus(startup=false) {
    const seq=++statusSeq;
    clearTimeout(timer);
    try {
      const next=await api("status");
      if (seq!==statusSeq) return;
      if(!next.canLibrary && !next.canReport) return gate("当前账号尚未获授权。");
      const prev=status;
      status=next; active=true;
      $("access").hidden=true; $("workspace").hidden=false;
      config();
      if(startup || prev.canReport!==next.canReport || prev.canLibrary!==next.canLibrary || prev.allReports!==next.allReports || prev.canLink!==next.canLink) {
        modal.close(); chooseHash();
      } else {
        syncUI();
        const sources=kind==="effects"?["orders","detail"]:[kind];
        if(sources.some(k=>prev.sync?.[k]?.state==="running" && next.sync?.[k]?.state!=="running")) list();
      }
      if(Object.values(next.sync||{}).some(x=>x?.state==="running")) timer=setTimeout(refreshStatus,3000);
    } catch(e) {
      if(seq!==statusSeq) return;
      if(startup) gate(e.message);
      else problem("状态更新失败，请刷新。"+e.message);
    }
  }
  function setBoard(value,updateHash=true){
    board=Object.hasOwn(boardNames,value)?value:"";
    if(updateHash) history.replaceState(null,"",board?"#catalog/"+board:"#catalog");
    for(const b of $("boardBar").querySelectorAll("[data-board]")){
      b.setAttribute("aria-pressed",b.dataset.board===board);
    }
    set("note",board?"按官网原名次排序，仅匹配英文版短剧 ID。点击剧目编号可查看同剧其他语言。"
      :"默认按上架时间排序。上新筛选使用北京时间，点击剧目编号可查看同剧其他语言。");
    set("boardState","");
  }
  function renderBoards(boards={}){
    const warnings=[];
    for(const [key,name] of Object.entries(boardNames)){
      const b=$("boardBar").querySelector('[data-board="'+key+'"]');
      const info=boards[key];
      b.querySelector("span").textContent=info?.lastSuccessAt?info.active+"/"+info.total:"—";
      b.title=info?.lastSuccessAt?"更新于 "+localTime(info.lastSuccessAt):"尚未同步";
      if(info?.error && (!board || board===key)){
        warnings.push(name+"同步失败（"+info.error+"）"+(info.lastSuccessAt?"，保留 "+localTime(info.lastSuccessAt)+" 的数据":"，暂无可用快照"));
      }
    }
    const info=boards[board];
    let detail="";
    if(board){
      const source=url(info?.url);
      detail=(info?.lastSuccessAt?"更新于 "+esc(localTime(info.lastSuccessAt)):"尚未同步")
        +"　·　每天北京时间 8 点后同步"+(source?'　<a target="_blank" rel="noopener noreferrer" href="'+esc(source)+'">官网原榜 ↗</a>':"");
      if(info?.missing?.length){
        detail+='<details><summary>暂未入库 '+info.missing.length+' 部</summary><ul>'
          +info.missing.map(x=>'<li>第 '+esc(x.position)+' 名　'+esc(x.title)+'　<span>ID '+esc(x.id)+'</span></li>').join("")
          +'</ul></details>';
      }
    }
    $("boardState").innerHTML=detail+warnings.map(s=>'<div class="stale">'+esc(s)+'，下一同步日再检查。</div>').join("");
  }
  function selectView(k,initialBoard="") {
    if(!active) return;
    kind=k;
    const tab=labels[k] && ["detail","campaign","summary"].includes(k)?"ads":k;
    const report=tab==="orders" || tab==="ads" || tab==="effects";
    codeFilter="";
    $("datePresets").hidden=!report;
    $("dimensions").hidden=kind!=="effects";
    $("totals").hidden=true;
    $("charts").hidden=$("tagField").hidden=$("recentField").hidden=kind!=="catalog";
    $("mineField").hidden=kind!=="links"||!status.allReports;
    $("refundField").hidden=kind!=="orders";
    $("copyIds").hidden=$("copyCodes").hidden=kind!=="catalog";
    $("status").disabled=false;
    set("bulkNote",kind==="catalog"?"复制与导出覆盖全部匹配记录。剧目编号由 NetShort 提供，多语言版本可共用。":"导出当前筛选的所有页");
    QuickNav.setActive("#quickNav",report?"netshortReport":"netshortLibrary");
    document.querySelectorAll("[data-view]").forEach(b=>b.setAttribute("aria-pressed",b.dataset.view===tab));
    document.querySelectorAll("[data-kind]").forEach(b=>b.setAttribute("aria-pressed",b.dataset.kind===k));
    $("adTabs").hidden=tab!=="ads";
    $("queryField").hidden=!prompts[k]; $("q").placeholder=prompts[k]||"";
    $("langField").hidden=k!=="catalog";
    $("statusField").hidden=!statusOptions[k];
    $("statusField").firstChild.nodeValue=k==="catalog"?"上架状态":k==="links"?"建链状态":"订单状态";
    $("status").innerHTML='<option value="">全部状态</option>'+Object.entries(statusOptions[k]||{}).map(([v,s])=>`<option value="${v}">${s}</option>`).join("");
    $("startField").hidden=$("endField").hidden=!report;
    set("note",k==="orders"?"按 UTC+0 统计。列表按创建日筛选，清空日期可查全部。同步按支付日，税后金额不代表佣金，空金额用 — 表示。"
      :tab==="ads"?"按 UTC+0 收益日统计，分成以结算单为准。日汇总、链接和活动是同一笔收益的不同维度，请勿相加。"
      :k==="effects"?"按 UTC+0 统计订单创建日和广告收益日。仅汇总已支付订单，退款单独计数，广告只取按链接明细。空金额或缺少记录显示 —，实际分成以结算单为准。"
      :k==="links"?"同一人、同一推广目标和参数复用既有链接。待核对的请求请查原记录，避免重复创建。"
      :"");
    $("columns").innerHTML="<tr>"+labels[k].map(s=>"<th scope='col'>"+s+"</th>").join("")+"</tr>";
    syncUI();
    $("filters").reset();
    if(k==="catalog"){
      $("status").value="1";
      setBoard(initialBoard,false);
    }
    if(report){
      const {start,end}=recentUtcWeek();
      $("start").value=start; $("end").value=end;
    }
    search();
  }
  function chooseHash(){
    if(!active) return;
    const key=location.hash;
    if(status.canReport && (!status.canLibrary || ["#reports","#ads","#effects"].includes(key))) selectView(key==="#ads"?"detail":key==="#effects"?"effects":"orders");
    else if(status.canLink && key==="#links") selectView("links");
    else selectView("catalog",key.startsWith("#catalog/")?key.slice(9):"");
  }
  function search(){
    if(!$("startField").hidden && $("start").value && $("end").value && $("start").value>$("end").value) return problem("结束日期不能早于开始日期。");
    const selected=Array.from($("dimensions").querySelectorAll("select"),el=>el.value).filter(Boolean);
    if(kind==="effects"&&new Set(selected).size!==selected.length) return problem("请使用不同的分组维度。");
    if(kind==="effects"&&(!$("start").value||!$("end").value)) return problem("请选择分析起止日期。");
    args={};
    if(kind==="catalog" && board) args.board=board;
    $("sameCode").hidden=!codeFilter;
    if(codeFilter){args.code=codeFilter;set("sameCode","编号 "+codeFilter+" ×");}
    if(kind==="effects"){
      groups=selected;args.dims=groups.join(",");
      labels.effects=[...groups.map(k=>dims[k]),...Object.values(metrics)];
      $("columns").innerHTML="<tr>"+labels.effects.map(s=>"<th scope='col'>"+s+"</th>").join("")+"</tr>";
    }
    for (const id of ["q","language","status","start","end","recent","tag","mine","refund"]) {
      if(!$(id).parentElement.hidden && $(id).value.trim()) args[id]=$(id).value.trim();
    }
    page=1; list();
  }
  function button(action,label,primary=false,disabled=false){
    return `<button type="button" data-do="${action}" class="${primary?"primary":"plain"}" ${disabled?"disabled":""}>${esc(label)}</button>`;
  }
  function row(item,index){
    const id=val(item.shortPlayId), link=val(item.linkId);
    let cells;
    if(kind==="catalog"){
      const cover=url(item.shortPlayCover);
      const live=String(item.status)==="1";
      const tags=Object.entries(boardNames).filter(([key])=>item.toplistRanks?.[key])
        .map(([key,label])=>'<span class="'+key+'">'+label+' 第 '+esc(item.toplistRanks[key])+' 名</span>').join("");
      cells=[
        `<div class="row">${cover?`<img loading="lazy" referrerpolicy="no-referrer" class="cover" src="${esc(cover)}" alt="">`:""}<div class="wrap"><div class="rankTags">${tags}</div><strong>${val(item.shortPlayName)}</strong>${item.name_cn!==item.shortPlayName?note(item.name_cn):""}<p>ID ${id}</p>${item.shortPlayLibraryRemark?button("versions","编号 "+item.shortPlayLibraryRemark):""}</div></div>`,
        val(item.language),val(item.free_chapter_count)+" / "+val(item.totalEpisode),val(item.publiced_at||item.publishTime),
        live?pill("已上架","good"):pill("已下架"),
        '<div class="row">'+button("info","详情")+button("episodes","分集",false,!status.configured||!live)+button("materials","素材",false,!status.configured||!live)
          +(status.canLink?button("create",item.myLinks?"我的链接 ("+item.myLinks+")":"推广",true,!item.myLinks&&(!linkEnabled()||!live)):"")+"</div>"];
    } else if(kind==="effects"){
      cells=[...groups.map(k=>`<div class="wrap">${val(item[k])}</div>`),...Object.keys(metrics).map(k=>val(item[k]))];
    } else if(kind==="links"){
      cells=[link,item.linkType==2?"App":"短剧 "+id,val(item.channelNo)+note(item.subChannel),`<div class="wrap">${val(item.subId)}${note(item.customExt)}</div>`,val(localTime(item.createdAt)),
        pill(linkNames[item.state]||"待核对",item.state==="succeeded"?"good":"warn"),button("viewLink","查看链接")];
    } else if(kind==="orders"){
      cells=[val(item.orderId)+note(item.theaterId),link,val(item.createTime),val(item.orderAmount),val(item.afterFeeAmount),
        pill(statusOptions.orders[item.orderStatus]||"未知",item.orderStatus==2?"good":"warn"),button("order","详情")];
    } else {
      cells=[val(item.date)];
      if(kind!=="summary") cells.push(link);
      if(kind==="campaign") cells.push(`<div class="wrap">${val(item.campaign)}</div>`);
      cells.push(val(item.ad_revenue_dollars));
    }
    return `<tr data-index="${index}">${cells.map((x,i)=>`<td data-label="${labels[kind][i]}"><div>${x}</div></td>`).join("")}</tr>`;
  }
  function plot(id,pairs){
    let low=0,high=0;
    for(const [,v] of pairs){
      if(v!=null&&Number.isFinite(+v)){low=Math.min(low,+v);high=Math.max(high,+v);}
    }
    const span=high-low||1;
    $(id).innerHTML=pairs.map(([label,value])=>{
      const n=Number.isFinite(+value)?+value:0;
      const left=100*(Math.min(0,n)-low)/span;
      const width=100*Math.abs(n)/span;
      return `<div class="plotRow"><span title="${esc(label)}">${esc(label)}</span><i aria-hidden="true"><b class="${n<0?"negative":""}" style="left:${left}%;width:${width}%"></b></i><strong>${val(value)}</strong></div>`;
    }).join("")||note("所选指标暂无可排名的记录。");
  }
  function breakdown(data){
    if(!data.total||!data.trend||!data.rankings)return;
    const picker=$("metric");
    const draw=()=>{
      const field=picker.value;
      plot("daily",data.trend.map(r=>[r.day,r[field]]));
      plot("leaders",(data.rankings[field]||[]).map((r,i)=>[(i+1)+". "+r.labels.join(" / "),r.value]));
    };
    // Retain the chosen metric while paging. On first use prefer a known amount.
    if(!picker.dataset.chosen)picker.value=["afterFeeUsd","paidUsd","adUsd","paid","refunded"].find(k=>data.rankings[k]?.length)||"paid";
    picker.onchange=()=>{picker.dataset.chosen="yes";draw();};
    set("rankDims",groups.map(k=>dims[k]).join(" / "));
    draw();$("breakdown").hidden=false;
  }
  async function list(){
    if(!active) return;
    const seq=++listSeq;
    const empty=message=>`<tr><td class="empty" colspan="${labels[kind].length}">${esc(message)}</td></tr>`;
    $("rows").innerHTML=empty("正在载入…");
    $("totals").hidden=$("breakdown").hidden=true;
    $("copyIds").disabled=$("copyCodes").disabled=$("exportAll").disabled=true;
    $("metric").onchange=null;
    $("prev").disabled=$("next").disabled=true;
    set("summary",""); set("page",""); $("problem").hidden=true;
    const size=Number($("size").value);
    try{
      const data=await api(kind+"?"+new URLSearchParams({...args,page,size}));
      if(seq!==listSeq || !active) return;
      const last=Math.max(1,Math.ceil(data.total/size));
      if(page>last){page=last; return list();}
      rows=data.list;
      if(kind==="catalog") renderBoards(data.boards);
      $("exportAll").disabled=!data.total;
      $("copyIds").disabled=$("copyCodes").disabled=!data.total;
      set("bulkNote",kind==="catalog"?"复制与导出覆盖全部匹配记录。剧目编号由 NetShort 提供，多语言版本可共用。":"导出当前筛选的所有页");
      if(kind==="effects"&&data.summary){
        breakdown(data);
        $("totals").hidden=false;
        $("totals").innerHTML=Object.entries(metrics).map(([k,title])=>`<div><span>${title}${k.endsWith("Usd")?" (USD)":""}</span><strong>${data.total?val(data.summary[k]):"—"}</strong></div>`).join("");
      }
      $("rows").innerHTML=rows.length?rows.map(row).join(""):empty(!status.configured?"暂无匹配的本地数据":kind==="effects"?"所选范围暂无可归属的订单或广告记录。":"暂无符合条件的记录");
      $("prev").disabled=page<=1; $("next").disabled=page>=last;
      set("summary",`共 ${data.total} 条`); set("page",`${page} / ${last}`);
    }catch(e){
      if(seq!==listSeq || !active) return;
      $("rows").innerHTML=empty("未能读取记录"); problem(e.message);
    }
  }

  function asset(label,raw,editable=false){
    const safe=url(raw);
    if(!safe) return `<div class="asset"><span>${esc(label)}</span>地址不可用</div>`;
    return `<div class="asset"><span>${esc(label)}</span>
      ${editable?`<input aria-label="${esc(label)}" value="${esc(safe)}" readonly>`:""}
      <a class="open" href="${esc(safe)}" target="_blank" rel="noopener noreferrer">打开</a>
      <button data-copy type="button">复制地址</button></div>`;
  }
  function describe(item){
    const lang=item.supportLanguages;
    const chapters=Array.isArray(item.chapterList)?item.chapterList:[];
    const metadata=[
      ["短剧 ID",item.shortPlayId],["剧目编号",item.shortPlayLibraryRemark],["中文名",item.nameCn||item.name_cn],["语言",item.language],
      ["免费集数",item.free_chapter_count],["总集数",item.totalEpisode],["上架时间",item.publiced_at],["授权时间",item.auth_time],
      ["支持语言",Array.isArray(lang)?lang.join("、"):lang],["标签",Array.isArray(item.tags)?item.tags.join("、"):item.tags]
    ];
    return fields(metadata)+note(item.shotIntroduce)+(chapters.length?`<details><summary>分集封面（${chapters.length}）</summary><div class="stack">${chapters.map(c=>asset("第 "+c.chapterNumber+" 集",c.chapterCover)).join("")}</div></details>`:"");
  }
  async function copyText(value,success){
    if(!value)return toast("暂无匹配的记录。");
    try{await navigator.clipboard.writeText(value);toast(success);}
    catch{
      show("手动复制",'<textarea id="manualCopy" rows="10" readonly aria-label="复制内容"></textarea>'+note("浏览器未允许自动复制。内容已选中，可直接复制。"));
      $("manualCopy").value=value;$("manualCopy").select();
    }
  }
  let saving=null;
  function batchState(msg){
    const box=$("saving");
    box.hidden=false;
    box.querySelector("span").textContent=msg;
    const control=box.querySelector("button");
    control.textContent=saving?"取消下载":"关闭提示";
    control.onclick=()=>{if(saving)saving.abort();else box.hidden=true;};
    if($("stopBatch")){
      $("stopBatch").hidden=!saving;
      $("stopBatch").onclick=()=>saving?.abort();
    }
    if($("batchState"))set("batchState",msg);
    if($("savePick"))$("savePick").disabled=!!saving||!$("mediaList").querySelector("[data-pick]:checked");
  }
  async function savePicked(entries,storyId){
    if(saving||!entries.length)return;
    const ctrl=saving=new AbortController(), {signal}=ctrl;
    let done=0,folder="",error="";
    const failed=[];
    batchState("请选择保存目录。浏览器会在其中新建独立的 NetShort 文件夹。");
    try{
      const parent=await window.showDirectoryPicker({mode:"readwrite"});
      if(signal.aborted)return;
      const name="NetShort-"+storyId+"-"+crypto.randomUUID().replaceAll("-","").slice(0,12);
      const dir=await parent.getDirectoryHandle(name,{create:true});
      folder=name;
      const extensions={"video/mp4":"mp4","video/quicktime":"mov","video/webm":"webm","image/jpeg":"jpg","image/png":"png","image/webp":"webp"};
      for(const item of entries){
        if(signal.aborted)break;
        batchState(`正在保存 ${item.label}，已完成 ${done} / ${entries.length}。下载期间请保持页面打开。`);
        try{
          if(!item.key)throw new Error("unsupported");
          const res=await fetch("/api/netshort/download?key="+encodeURIComponent(item.key),
            {signal,credentials:"same-origin",cache:"no-store",redirect:"error"});
          const ext=extensions[res.headers.get("Content-Type")?.split(";")[0]];
          if(!res.ok||!ext||!res.body)throw new Error("unavailable");
          const file=await dir.getFileHandle(`${item.label}.${ext}`,{create:true});
          if((await file.getFile()).size)throw new Error("exists");
          await res.body.pipeTo(await file.createWritable(),{signal});
          done++;
        }catch(e){
          if(signal.aborted)break;
          failed.push(item.label);
        }
      }
    }catch(e){
      if(e.name==="AbortError")ctrl.abort();
      else error="无法写入所选文件夹，可改用单项下载。";
    }finally{
      saving=null;
      batchState((signal.aborted?"已取消。":"")+error+`已保存 ${done} / ${entries.length} 项${folder?"，目录 "+folder:""}。`+
        (failed.length?"未保存 "+failed.join("、")+"。请刷新素材后重试或打开原地址。":""));
    }
  }
  function mediaPicker(items,episodes,storyId){
    const names={video:"视频",poster:"海报",cover:"封面"};
    const entries=items.map((r,i)=>({label:episodes?"第 "+r.order+" 集":(names[r.materialType]||"素材")+" "+(i+1),
      href:url(episodes?r.url:r.materialUrl),video:episodes||r.materialType==="video",key:episodes?"":r.downloadKey}));
    if(!entries.length){$("resources").innerHTML=note(episodes?"暂无可播放的免费分集。":"暂无该语种的官方素材。");return;}
    const batch=!episodes&&typeof window.showDirectoryPicker==="function"&&entries.some(e=>e.key);
    $("resources").innerHTML=`<div class="row" id="pickTools"><button id="checkAll">全选可用项</button><button id="clearPick">取消选择</button><button id="onlyPick" aria-pressed="false">只看已选</button><button id="copyPick">复制所选地址</button>
      ${batch?'<button class="primary" id="savePick">保存所选到本地</button>':""}<span id="picked" class="muted"></span></div>
      ${batch?'<div class="row"><p id="batchState" role="status"></p><button id="stopBatch" hidden>取消下载</button></div>':""}
      <div id="preview" hidden></div>
      <div id="mediaList" class="stack">${entries.map(({label,href,key},i)=>!href?asset(label,""):`<div class="asset"><label class="row"><input type="checkbox" data-pick="${i}">${esc(label)}</label>
      <button data-preview="${i}">预览</button>
      ${key?`<a class="open" href="/api/netshort/download?key=${encodeURIComponent(key)}" download>下载</a>`:""}
      <a class="open" href="${esc(href)}" target="_blank" rel="noopener noreferrer">打开</a>
      <button type="button" data-address="${i}">复制地址</button></div>`).join("")}</div>`;
    const boxes=Array.from($("mediaList").querySelectorAll("[data-pick]"));
    const chosen=()=>boxes.filter(el=>el.checked).map(el=>entries[el.dataset.pick].href);
    const paint=()=>{
      const n=chosen().length;
      const prior=$("onlyPick").getAttribute("aria-pressed")==="true";
      if(prior&&$("closePreview"))$("closePreview").click();
      set("picked",`已选 ${n} / ${boxes.length}${episodes?"":" · 地址可能过期，请及时使用"}`);
      $("copyPick").disabled=!n;
      if(batch)$("savePick").disabled=!!saving||!n;
      const only=n&&prior;
      $("onlyPick").disabled=!n;
      $("onlyPick").setAttribute("aria-pressed",String(!!only));
      set("onlyPick",only?"查看全部":"只看已选");
      for(const el of $("mediaList").children)el.hidden=!!only&&!el.querySelector("input:checked");
    };
    $("onlyPick").onclick=()=>{
      if($("closePreview"))$("closePreview").click();
      $("onlyPick").setAttribute("aria-pressed",String($("onlyPick").getAttribute("aria-pressed")!=="true"));
      paint();
    };
    if(batch){
      $("savePick").onclick=()=>savePicked(boxes.filter(b=>b.checked).map(b=>entries[b.dataset.pick]),storyId);
      if(saving)batchState($("saving").querySelector("span").textContent);
    }
    const toggle=value=>{boxes.forEach(box=>box.checked=value);paint();};
    $("checkAll").onclick=()=>toggle(true);$("clearPick").onclick=()=>toggle(false);
    $("copyPick").onclick=()=>copyText(chosen().join("\n"),"已复制 "+chosen().length+" 条地址。");
    $("mediaList").onchange=paint;paint();
    $("mediaList").onclick=e=>{
      const b=e.target.closest("button");if(!b)return;
      if(b.dataset.address!=null)return copyText(entries[b.dataset.address].href,"地址已复制。");
      preview(Number(b.dataset.preview));
    };
    function preview(index){
      const m=entries[index],view=$("preview");
      if(!m||!m.href)return;
      const visible=boxes.filter(el=>!el.closest(".asset").hidden).map(el=>Number(el.dataset.pick));
      const position=visible.indexOf(index);
      view.hidden=false;
      view.innerHTML=`<div class="bar"><strong>${esc(m.label)}</strong><div class="row">
        <button id="backPreview" ${position<=0?"disabled":""}>上一条</button>
        <button id="nextPreview" ${position>=visible.length-1?"disabled":""}>下一条</button>
        <button id="closePreview">关闭预览</button></div></div>`+
        (m.video?`<video controls playsinline preload="metadata" src="${esc(m.href)}"></video>`:
          `<img referrerpolicy="no-referrer" alt="${esc(m.label)}" src="${esc(m.href)}">`);
      $("backPreview").onclick=()=>preview(visible[position-1]);
      $("nextPreview").onclick=()=>preview(visible[position+1]);
      $("closePreview").onclick=()=>{view.replaceChildren();view.hidden=true;};
      view.querySelector("img,video").onerror=e=>{
        const p=document.createElement("p");p.textContent="无法预览，请尝试打开原地址或刷新素材。";
        e.currentTarget.replaceWith(p);
      };
      view.scrollIntoView({block:"nearest"});
    }
  }
  async function story(item,mode,language=item.language||"all"){
    const seq=show(item.shortPlayName||"短剧资料",`
      <div class="row segments">${[["info","详情"],["episodes","免费分集"],["materials","官方素材"]].map(([k,title])=>
        `<button data-story="${k}" aria-pressed="${mode===k}" ${k!=="info"&&(!status.configured||item.status!=1)?"disabled":""}>${title}</button>`).join("")}
        ${status.canLink?button("create",item.myLinks?"我的推广链接":"创建推广链接",true,!item.myLinks&&(!linkEnabled()||item.status!=1)):""}
      </div>
      ${mode==="materials"?`<label>素材语言<select id="sourceLang"><option value="all">全部语言</option>${options([...new Set([item.language,...(status.catalog?.languages||[])].filter(Boolean))])}</select></label>`:""}
      <div class="stack" id="resources">${mode==="info"?describe(item):""}</div><p id="load"></p>`);
    $("content").querySelectorAll("[data-story]").forEach(b=>b.onclick=()=>story(item,b.dataset.story));
    const create=$("content").querySelector("[data-do=create]");
    if(create) create.onclick=()=>promote(item);
    if(!status.configured) return;
    const params=new URLSearchParams({shortPlayId:item.shortPlayId});
    if(mode==="materials"){
      $("sourceLang").value=language;
      $("sourceLang").onchange=e=>story(item,mode,e.target.value);
      params.set("language",language);
    }
    set("load","正在读取在线数据…");
    try {
      const data=await api(mode+"?"+params);
      if(seq!==modalSeq || !modal.open) return;
      set("load","");
      if(mode==="info") $("resources").innerHTML=describe({...item,...data});
      else {
        mediaPicker(data.list,mode==="episodes",item.shortPlayId);
      }
    } catch(e) {
      if(seq===modalSeq && modal.open){set("load",""); problem(e.message);}
    }
  }
  function order(item){
    show("订单详情",fields([
      ["订单号",item.orderId],["订单状态",statusOptions.orders[item.orderStatus]],["剧目 ID",item.theaterId],["章节 ID",item.chapterId],
      ["创建时间",item.createTime],["退款时间",item.refundTime],["支付金额（USD）",item.orderAmount],["税后金额（USD）",item.afterFeeAmount],
      ["实付原值",item.amount],["原币种",item.currencyType],["下单语言",item.language],["链接 ID",item.linkId],
      ["首次归因活动",item.campaign],["点击 ID",item.clickId],["渠道推广码",item.promotionCode]
    ])+note("金额留空可能与权限有关，退款金额与分成需按结算账单核对。"));
  }
  async function promote(item){
    if(!item.myLinks)return buildLink(item);
    const seq=show("我的推广链接",note("正在查询本人原始回执…"));
    try{
      const data=await api("links?"+new URLSearchParams({storyId:item.shortPlayId,mine:"1",size:"100"}));
      if(seq!==modalSeq||!modal.open)return;
      const history=data.list.filter(x=>x.state!=="rejected");
      $("content").innerHTML=note(item.shortPlayName+" · "+item.language+" · 仅显示本人记录")
        +history.map((r,i)=>`<div class="receipt"><div class="bar"><strong>${val(r.channelNo)} · ${esc(linkNames[r.state]||"待核对")}</strong><button data-receipt="${i}">查看回执</button></div>${note([r.subChannel,r.subId,r.customExt,localTime(r.createdAt)].filter(Boolean).join(" · "))}
        ${r.state==="succeeded"?asset(r.shortLinkUrl?"推广短链":"推广长链",r.shortLinkUrl||r.linkUrl,true):note("保留原请求，核实前请勿重复提交。")}</div>`).join("")
        +(data.total>100?note("这里只显示最近 100 条，请到推广链接页查看其余记录。"):"")
        +(item.status==1&&linkEnabled()?'<button id="variant">按其他参数建链</button>':"");
      for(const b of $("content").querySelectorAll("[data-receipt]"))b.onclick=()=>viewLink(history[b.dataset.receipt]);
      if($("variant"))$("variant").onclick=()=>buildLink(item);
    }catch(e){if(seq===modalSeq&&modal.open)problem(e.message);}
  }
  function viewLink(item){
    const complete=item.state==="succeeded";
    const verify=!complete && item.state!=="rejected";
    const links=[["推广长链","linkUrl"],["推广短链","shortLinkUrl"],["曝光链接","expandLinkUrl"]];
    const seq=show("推广链接 · "+(linkNames[item.state]||"待核对"),
      (item.reused?note("已找到相同参数的原请求，直接显示原回执，未重复建链。"):"")
      +(complete?links.filter(([,key])=>item[key]).map(([name,key])=>asset(name,item[key],true)).join(""):"")
      +(verify?'<p class="notice">建链结果待核对。请保留请求编号，通过原记录查询，不要重复提交。</p>':"")
      +(item.error?`<p class="error">${esc(item.error)}</p>`:"")
      +fields([["链接 ID",item.linkId],["推广目标",item.linkType==2?"App":item.shortPlayId],["渠道号",item.channelNo],
        ["子媒体",item.subChannel],["子账号",item.subId],["备注",item.customExt],["请求编号",item.requestId],
        ["创建时间",item.createdAt],["建链人",item.createdBy],["追踪 ID",item.traceId]])
      +(verify?'<button type="button" id="lookup">查询建链结果</button>':""));
    if(verify) $("lookup").onclick=async e=>{
      const b=e.currentTarget; b.disabled=true;
      try {
        const result=await api("link?"+new URLSearchParams({requestId:item.requestId}));
        if(seq===modalSeq && modal.open) viewLink(result);
      } catch(err) {
        if(seq===modalSeq && modal.open) problem(err.message);
      } finally {b.disabled=false;}
    };
  }
  function buildLink(item){
    if(posting) return toast("上一次建链请求正在处理中，请稍后查看原记录。");
    if(!linkEnabled()) return;
    const seq=show("新建推广链接",`
      <form id="newLink">
        <div class="grid">
          <label>推广目标<select name="linkType" id="type"><option value="1">指定短剧</option><option value="2">App</option></select></label>
          <label>授权渠道<select name="channelNo" required>${options(status.channels)}</select></label>
        </div>
        <label id="storyField">短剧 ID<input id="storyId" name="shortPlayId" value="${esc(item?.shortPlayId)}" maxlength="128" required></label>
        <div class="grid">
          <label>子媒体<input name="subChannel" maxlength="128" placeholder="如 tiktok"></label>
          <label>子账号<input name="subId" maxlength="128" placeholder="可选"></label>
        </div>
        <label>备注<input name="customExt" maxlength="128" placeholder="可填发布任务编号，方便后续查找"></label>
        <p>子媒体、子账号和备注均为可选项，各限 128 个字符，不能含空白或 &amp; ? #。</p>
        <div class="row end"><button type="button" data-close>取消</button><button id="submitLink" class="primary">创建链接</button></div>
      </form>`);
    const requestId=crypto.randomUUID();
    $("type").onchange=()=>{ $("storyField").hidden=$("storyId").disabled=$("type").value==="2"; };
    $("newLink").onsubmit=async e=>{
      e.preventDefault();
      if(posting || seq!==modalSeq) return;
      const data=Object.fromEntries(new FormData(e.currentTarget));
      data.linkType=Number(data.linkType);
      if(data.shortPlayId!==undefined && !data.shortPlayId.trim()) return problem("请填写短剧 ID。");
      for(const key of ["subChannel","subId","customExt"]){
        if(/[\s&?#]/.test(data[key])) return problem("请删除子媒体、子账号和备注中的空白、&、? 或 #。");
        if(!data[key]) delete data[key];
      }
      const payload={requestId,...data};
      posting=true;
      $("content").innerHTML=note("正在提交，请勿重复创建。若关闭此窗口，请到推广链接页查询结果。")+fields([["请求编号",requestId]]);
      $("message").hidden=true;
      try {
        const result=await api("links",payload);
        if(seq===modalSeq && modal.open) viewLink(result);
      } catch(err) {
        if(seq===modalSeq && modal.open) viewLink({...payload,state:[400,403,404].includes(err.status)?"rejected":"unknown",error:err.message});
      } finally {
        posting=false;
        if(["links","catalog"].includes(kind) && active) list();
      }
    };
  }
  function syncDialog(){
    if(!status.canManage||!status.configured||busySync) return;
    if(kind==="catalog") return runSync({kind});
    const days=kind==="orders"?31:30;
    const defaults=recentUtcWeek();
    show("同步"+({orders:"订单",summary:"广告日汇总",detail:"链接收益",campaign:"活动收益"})[kind],`
      <form id="range"><p>${kind==="orders"?"按支付日拉取订单，本地列表按创建日筛选。":"按收益日同步当前维度。"}日期均为 UTC+0。同步范围不受列表关键词限制，单次最多 ${days} 天。</p>
        <div class="grid">
          <label>开始日期<input name="start" type="date" required value="${esc(args.start||defaults.start)}"></label>
          <label>结束日期<input name="end" type="date" required value="${esc(args.end||defaults.end)}"></label>
        </div>
        <div class="row end"><button type="button" data-close>取消</button><button class="primary">开始同步</button></div>
      </form>`);
    $("range").onsubmit=e=>{
      e.preventDefault();
      const {start,end}=Object.fromEntries(new FormData(e.currentTarget));
      if(end<start || (Date.parse(end)-Date.parse(start))/86400000>=days) return problem("请选择正确的起止日期，最多 "+days+" 天。");
      modal.close(); runSync({kind,start,end});
    };
  }
  async function runSync(payload){
    if(busySync) return;
    busySync=true; syncUI(); $("problem").hidden=true;
    try {
      await api("sync",payload);
      if(!active) return;
      toast("已提交同步任务。");
      status.sync={...status.sync,[payload.kind]:{...payload,state:"running",startedAt:"已提交"}};
      await refreshStatus();
    } catch(e) {
      if(active) problem(e.message);
    } finally {
      busySync=false;
      if(active) syncUI();
    }
  }
  function renderAuth(){
    UiTopbar.render({auth,userCard:"#userCard",authButton:"#authButton",refreshButton:"#refresh"});
    QuickNav.render({container:"#quickNav",auth,activeKey:["#effects","#reports","#ads"].includes(location.hash)?"netshortReport":"netshortLibrary"}).catch(()=>{});
  }
  function drawer(open){
    $("sidebar").classList.toggle("open",open);
    $("mask").hidden=!open;
    $("menu").setAttribute("aria-expanded",String(open));
  }
  $("menu").onclick=()=>drawer(true);
  $("mask").onclick=()=>drawer(false);
  $("quickNav").addEventListener("click",e=>{ if(e.target.closest("a")) drawer(false); });
  window.addEventListener("keydown",e=>{ if(e.key==="Escape") drawer(false); });
  $("authButton").onclick=()=>UiTopbar.handleAuthAction({auth});
  $("filters").onsubmit=e=>{e.preventDefault();search();};
  $("boardBar").onclick=e=>{
    const b=e.target.closest("[data-board]");
    if(!b||kind!=="catalog") return;
    setBoard(b.dataset.board);
    search();
  };
  $("filters").oninput=()=>{
    $("copyIds").disabled=$("copyCodes").disabled=$("exportAll").disabled=true;
    set("bulkNote","筛选条件已更改，请先查询。");
  };
  $("refund").onchange=()=>{
    $("status").disabled=!!$("refund").value;$("status").value=$("refund").value?"3":"";
    set("note",$("refund").value?"按 UTC+0 退款完成日筛选本地已退款记录，缺失退款时间无法匹配日期。较早支付的订单需按原支付日补拉。":"按 UTC+0 创建日筛选，按支付日同步。税后金额不代表佣金。");
    search();
  };
  $("datePresets").onclick=e=>{
    const b=e.target.closest("[data-days]");if(!b)return;
    const {start,end}=recentUtcWeek(Number(b.dataset.days));$("start").value=start;$("end").value=end;search();
  };
  $("sameCode").onclick=()=>{codeFilter="";search();};
  async function copyCatalog(output,b){
    const seq=listSeq;b.disabled=true;
    try{
      const result=await api("catalog?"+new URLSearchParams({...args,output}));
      if(active&&seq===listSeq)await copyText(result.ids.join("\n"),"已复制 "+result.ids.length+" 个"+(output==="ids"?"短剧 ID":"不重复的剧目编号")+"。");
    }catch(e){if(seq===listSeq)problem(e.message);}finally{b.disabled=false;}
  }
  $("copyIds").onclick=e=>copyCatalog("ids",e.currentTarget);
  $("copyCodes").onclick=e=>copyCatalog("codes",e.currentTarget);
  $("exportAll").onclick=()=>{
    const a=document.createElement("a");
    a.href="/api/netshort/"+kind+"?"+new URLSearchParams({...args,output:"csv"});
    a.download="netshort-"+kind+".csv";a.click();
  };
  $("clear").onclick=()=>{
    if(kind==="catalog") setBoard("");
    selectView(kind);
  };
  $("size").onchange=()=>{page=1; list();};
  $("prev").onclick=()=>{if(page>1){page--; list();}};
  $("next").onclick=()=>{page++; list();};
  $("action").onclick=()=>kind==="links"?buildLink():syncDialog();
  $("coverage").onclick=()=>show("NetShort 接口说明",note("CPS v4.5 · 下列为已适配的接口，实际可用性取决于当前应用的授权。")
    +'<div class="help">'+help.map(([name,desc])=>`<code>${esc(name)}</code><span>${esc(desc)}</span>`).join("")+"</div>"
    +note("订单和广告收益需要供应商授予金额权限并配置 IP 白名单。"));
  $("tabs").onclick=e=>{
    const b=e.target.closest("[data-view]");
    if(!b || b.hidden) return;
    const hash={catalog:"#catalog",links:"#links",orders:"#reports",ads:"#ads",effects:"#effects"}[b.dataset.view];
    if(location.hash!==hash) location.hash=hash; else chooseHash();
  };
  $("adTabs").onclick=e=>{
    const b=e.target.closest("[data-kind]");
    if(b&&!b.hidden) selectView(b.dataset.kind);
  };
  window.addEventListener("hashchange",()=>{ modal.close();chooseHash(); });
  $("rows").onclick=e=>{
    const b=e.target.closest("[data-do]");
    if(!b || b.disabled) return;
    const item=rows[Number(b.closest("tr").dataset.index)];
    const action=b.dataset.do;
    if(action==="versions"){
      codeFilter=item.shortPlayLibraryRemark;setBoard("");$("filters").reset();$("status").value="1";search();
    }
    else if(action==="create") promote(item);
    else if(action==="viewLink") viewLink(item);
    else if(action==="order") order(item);
    else story(item,action);
  };
  modal.addEventListener("close",()=>{if(!modal.open){++modalSeq;$("content").replaceChildren();}});
  modal.onclick=async e=>{
    if(e.target.closest("[data-close]")) return modal.close();
    const b=e.target.closest("[data-copy]");
    if(!b) return;
    const assetEl=b.closest(".asset");
    try{
      await navigator.clipboard.writeText(assetEl.querySelector("a").href);
      toast("地址已复制。");
    } catch {
      assetEl.querySelector("input")?.select();
      problem("浏览器未允许复制，请手动复制地址或右键复制链接。");
    }
  };
  async function boot(){
    try {
      const res=await fetch("/api/ui/topbar",{credentials:"same-origin",cache:"no-store"});
      auth=res.ok?await res.json():{authenticated:false};
      renderAuth();
      if(!auth.authenticated) return gate("请先使用飞书登录。");
      await refreshStatus(true);
    }catch {
      gate("无法加载登录状态，请刷新重试。");
      renderAuth();
    }
  }
  boot();
})();
