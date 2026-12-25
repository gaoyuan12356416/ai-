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
  const prompts = {catalog:"剧名、中文名或短剧 ID",links:"短剧、链接 ID、渠道、子账号或备注",orders:"订单号、链接 ID、剧目 ID 或活动",detail:"链接 ID",campaign:"链接 ID 或归因活动"};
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
  function recentUtcWeek(){
    const now=Date.now();
    const day=ms=>new Date(ms).toISOString().slice(0,10);
    return {start:day(now-6*86400000),end:day(now)};
  }
  const localTime = value => value && /Z$/.test(value) && Number.isFinite(Date.parse(value))
    ? new Date(value).toLocaleString("zh-CN",{hour12:false}) : value;
  function config() {
    const st=status;
    const env=st.environment;
    set("environment",!st.configured?"待配置":env==="test"?"测试环境":"正式环境");
    $("environment").className="pill "+(st.configured && env==="production"?"good":"warn");
    set("catalogStats",st.canLibrary && st.catalog ? `剧库 ${st.catalog.total} 部 · 已上架 ${st.catalog.active} 部 · ${st.catalog.languages.length} 种语言` : "");
    set("scope",st.allReports?"全部记录":st.canReport||st.canLink?"仅本人记录":"");
    const notice=!st.configured?"尚未配置 NetShort 接口。可以浏览本地数据，在线取材、同步和建链暂不可用。"
      :st.canLink && !st.channels?.length?"尚未配置推广渠道，暂不能创建链接。"
      :env==="test"?"当前使用测试环境，推广链接和收益数据仅供联调。":"";
    set("notice",notice); $("notice").hidden=!notice;
    document.querySelectorAll("[data-view]").forEach(el=>{
      el.hidden=({catalog:!st.canLibrary,links:!st.canLink,orders:!st.canReport,ads:!st.canReport})[el.dataset.view];
    });
    document.querySelector('[data-kind="summary"]').hidden=!st.allReports;
    const language=$("language").value;
    $("language").innerHTML='<option value="">全部语言</option>'+options(st.catalog?.languages||[]);
    if(language && st.catalog?.languages.includes(language)) $("language").value=language;
  }
  function linkEnabled(){return !!(status.canLink && status.configured && status.channels?.length);}
  function syncUI(){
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
        if(prev.sync?.[kind]?.state==="running" && next.sync?.[kind]?.state!=="running") list();
      }
      if(Object.values(next.sync||{}).some(x=>x?.state==="running")) timer=setTimeout(refreshStatus,3000);
    } catch(e) {
      if(seq!==statusSeq) return;
      if(startup) gate(e.message);
      else problem("状态更新失败，请刷新。"+e.message);
    }
  }
  function selectView(k) {
    if(!active) return;
    kind=k;
    const tab=labels[k] && ["detail","campaign","summary"].includes(k)?"ads":k;
    const report=tab==="orders" || tab==="ads";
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
      :k==="links"?"可用请求编号查询建链结果。若状态待核对，请保留编号，避免重复创建。":"");
    $("columns").innerHTML="<tr>"+labels[k].map(s=>"<th scope='col'>"+s+"</th>").join("")+"</tr>";
    syncUI();
    $("filters").reset();
    if(k==="catalog") $("status").value="1";
    if(report){
      const {start,end}=recentUtcWeek();
      $("start").value=start; $("end").value=end;
    }
    search();
  }
  function chooseHash(){
    if(!active) return;
    const key=location.hash;
    if(status.canReport && (!status.canLibrary || key==="#reports" || key==="#ads")) selectView(key==="#ads"?"detail":"orders");
    else if(status.canLink && key==="#links") selectView("links");
    else selectView("catalog");
  }
  function search(){
    if(!$("startField").hidden && $("start").value && $("end").value && $("start").value>$("end").value) return problem("结束日期不能早于开始日期。");
    args={};
    for (const id of ["q","language","status","start","end"]) {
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
      cells=[
        `<div class="row">${cover?`<img loading="lazy" referrerpolicy="no-referrer" class="cover" src="${esc(cover)}" alt="">`:""}<div class="wrap"><strong>${val(item.shortPlayName)}</strong>${item.name_cn!==item.shortPlayName?note(item.name_cn):""}<p>ID ${id}</p></div></div>`,
        val(item.language),val(item.free_chapter_count)+" / "+val(item.totalEpisode),val(item.publiced_at||item.publishTime),
        live?pill("已上架","good"):pill("已下架"),
        '<div class="row">'+button("info","详情")+button("episodes","分集",false,!status.configured||!live)+button("materials","素材",false,!status.configured||!live)
          +(status.canLink?button("create","推广",true,!linkEnabled()||!live):"")+"</div>"];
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
  async function list(){
    if(!active) return;
    const seq=++listSeq;
    const empty=message=>`<tr><td class="empty" colspan="${labels[kind].length}">${esc(message)}</td></tr>`;
    $("rows").innerHTML=empty("正在载入…");
    $("prev").disabled=$("next").disabled=true;
    set("summary",""); set("page",""); $("problem").hidden=true;
    const size=Number($("size").value);
    try{
      const data=await api(kind+"?"+new URLSearchParams({...args,page,size}));
      if(seq!==listSeq || !active) return;
      const last=Math.max(1,Math.ceil(data.total/size));
      if(page>last){page=last; return list();}
      rows=data.list;
      $("rows").innerHTML=rows.length?rows.map(row).join(""):empty(!status.configured?"暂无匹配的本地数据":"暂无符合条件的记录");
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
  async function story(item,mode,language=item.language||"all"){
    const seq=show(item.shortPlayName||"短剧资料",`
      <div class="row segments">${[["info","详情"],["episodes","免费分集"],["materials","官方素材"]].map(([k,title])=>
        `<button data-story="${k}" aria-pressed="${mode===k}" ${k!=="info"&&(!status.configured||item.status!=1)?"disabled":""}>${title}</button>`).join("")}
        ${status.canLink?button("create","创建推广链接",true,!linkEnabled()||item.status!=1):""}
      </div>
      ${mode==="materials"?`<label>素材语言<select id="sourceLang"><option value="all">全部语言</option>${options([...new Set([item.language,...(status.catalog?.languages||[])].filter(Boolean))])}</select></label>`:""}
      <div class="stack" id="resources">${mode==="info"?describe(item):""}</div><p id="load"></p>`);
    $("content").querySelectorAll("[data-story]").forEach(b=>b.onclick=()=>story(item,b.dataset.story));
    const create=$("content").querySelector("[data-do=create]");
    if(create) create.onclick=()=>buildLink(item);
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
        const types={video:"视频",poster:"海报",cover:"封面"};
        const items=data.list.map((r,i)=>mode==="episodes"?asset("第 "+r.order+" 集",r.url):asset((types[r.materialType]||"素材")+" "+(i+1),r.materialUrl));
        $("resources").innerHTML=items.join("")||note(mode==="episodes"?"暂无可播放的免费分集。":"暂无该语种的官方素材。");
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
  function viewLink(item){
    const complete=item.state==="succeeded";
    const verify=!complete && item.state!=="rejected";
    const links=[["推广长链","linkUrl"],["推广短链","shortLinkUrl"],["曝光链接","expandLinkUrl"]];
    const seq=show("推广链接 · "+(linkNames[item.state]||"待核对"),
      (complete?links.filter(([,key])=>item[key]).map(([name,key])=>asset(name,item[key],true)).join(""):"")
      +(verify?'<p class="notice">建链结果待核对。请保留请求编号，通过原记录查询，不要重复提交。</p>':"")
      +(item.error?`<p class="error">${esc(item.error)}</p>`:"")
      +fields([["链接 ID",item.linkId],["推广目标",item.linkType==2?"App":item.shortPlayId],["渠道号",item.channelNo],
        ["子媒体",item.subChannel],["子账号",item.subId],["备注",item.customExt],["请求编号",item.requestId],
        ["创建时间",item.createdAt],["追踪 ID",item.traceId]])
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
        if(kind==="links" && active) list();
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
    QuickNav.render({container:"#quickNav",auth,activeKey:location.hash==="#reports"||location.hash==="#ads"?"netshortReport":"netshortLibrary"}).catch(()=>{});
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
  $("clear").onclick=()=>selectView(kind);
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
    const hash={catalog:"#catalog",links:"#links",orders:"#reports",ads:"#ads"}[b.dataset.view];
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
    if(action==="create") buildLink(item);
    else if(action==="viewLink") viewLink(item);
    else if(action==="order") order(item);
    else story(item,action);
  };
  modal.addEventListener("close",()=>{++modalSeq;});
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
