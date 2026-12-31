(()=>{
"use strict";
const el=id=>document.getElementById(id);
const labels={fb:"Facebook",youtube:"YouTube",tt:"TikTok",x:"X"};
const status={verified:"已确认屏蔽",pending:"待核实",accepted:"已受理，待回查",failed:"失败",skipped:"已处理或放行",restoring:"恢复中",restored:"已手动恢复",own_comment:"自营评论已保留",own_reply:"自营回复已保留"};
const expanded=new Set(),sending=new Set();
let selected,pollTimer;
let auth={},state,dirty=false;
function node(tag,text,cls){const n=document.createElement(tag);n.textContent=text;if(cls)n.className=cls;return n}
function date(t){return t?new Date(t*1000).toLocaleString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false}):"尚未完成"}
function readIssue(lane,code){
 if(lane==="fb"){
  if(code==="missing_pages_read_user_content")return "缺少评论读取权限";
  if(code==="no_page_authorization")return "无可用主页授权";
  if(code==="http_400:10"||code==="http_403:10")return "平台拒绝读取，需核对主页访问权限";
  if(/^http_\d+:4$/.test(code))return "Meta 应用限流";
  if(code==="limited"||/^http_429:|^http_\d+:(17|32|613|80001)$/.test(code))return "Meta 限流";
 }
 if(code==="youtube.force-ssl")return "缺少 youtube.force-ssl 评论权限";
 if(/^(ConnectionError|ConnectTimeout|ReadTimeout|ChunkedEncodingError)$/.test(code))return "连接中断或超时";
 if(/^http_50[0234]:/.test(code))return "平台服务暂时异常";
 return code
}
function errorCounts(lane,v){
 const counts=new Map();
 for(const [code,count] of Object.entries(v.errors||{})){
  const label=readIssue(lane,code);
  counts.set(label,(counts.get(label)||0)+count)
 }
 const rest=(v.visited||0)-(v.ok||0)-[...counts.values()].reduce((sum,n)=>sum+n,0);
 if(rest>0)counts.set("其他异常",rest);
 return counts
}
async function api(path,body){
 const res=await fetch("/api/comment-watch/"+path,{credentials:"same-origin",cache:"no-store",...(body?{method:"POST",headers:{"Content-Type":"application/json","X-Comment-Watch":"1"},body:JSON.stringify(body)}:{})});
 const data=await res.json();if(!res.ok)throw Error(data.error||"读取失败");return data
}
function appendCard(container,card){
 if(!card)return;
 const panel=node("div","","share-card"),head=node("div","","share-heading");
 head.append(node("span","分享卡片"));
 if(card.origin==="readback")head.append(node("span","平台回查","card-source"));
 const title=node("div",card.title||"未提供标题","share-title");
 title.dir="auto";
 const link=node("div",card.url||"未获取目标网址","share-url");link.dir="ltr";
 const line=node("div","","share-heading");
 line.append(node("span","实际跳转链接"));
 if(card.url){
  const copy=node("button","复制链接","copy-card");
  copy.type="button";
  copy.onclick=async()=>{
   try{await navigator.clipboard.writeText(card.url);copy.textContent="已复制"}
   catch{
    const sel=window.getSelection(),range=document.createRange();
    range.selectNodeContents(link);sel.removeAllRanges();sel.addRange(range);
    copy.textContent="已选中，请复制"
   }
   setTimeout(()=>{copy.textContent="复制链接"},2200)
  };
  line.append(copy)
 }
 panel.append(head,title,line,link);
 container.append(panel)
}
function commentCell(r){
 const td=node("td","","comment-cell"),key=[r.lane,r.account,r.cid].join("/");
 if(!r.body){
  if(!r.card)td.append(node("small",r.body===""?"无文字内容":"未获取原文"));
  appendCard(td,r.card);return td
 }
 const body=node("div",r.body,"comment-body");
 body.dir="auto";td.append(body);
 const toggle=node("button","","expand");
 function show(open){
  body.classList.toggle("clamp",!open);
  toggle.textContent=open?"收起":"展开全文";
  toggle.setAttribute("aria-expanded",String(open));
 }
 show(expanded.has(key));toggle.hidden=true;
 toggle.onclick=()=>{expanded.has(key)?expanded.delete(key):expanded.add(key);show(expanded.has(key))};
 td.append(toggle);
 if(r.origin==="readback"&&r.card?.origin!=="readback")td.append(node("small","平台回查","source-note"));
 appendCard(td,r.card);
 return td
}
function measure(){
 for(const n of el("rows").querySelectorAll(".comment-body")){
  n.nextElementSibling.hidden=n.classList.contains("clamp")&&n.scrollHeight<=n.clientHeight+1
 }
}
function outcome(r){
 const note={own_first_preserved:"自营首评已保留",owner_reply_public:"自营回复仍公开",restored_non_link:"已恢复 · 非链接",restore_check:"恢复待核实",restore_visible:"已恢复 · 原已可见"}[r.reason];
 if(note)return note;
 if(r.state==="verified"&&r.reason?.startsWith("restore_")){
  const code=r.reason.slice(8);
  const why={changed:"内容已变更",reauthorize:"需重新授权",hide_permission:"权限不足",not_visible:"无法读取评论",visibility_unknown:"可见状态未知",comment_mismatch:"评论不匹配"}[code]||code;
  return "恢复失败 · "+why
 }
 return (status[r.state]||r.state)+(r.reason&&r.state==="failed"?" · "+r.reason:"")
}
function askRestore(r){
 selected=r;
 el("restoreTarget").textContent=[labels[r.lane],r.account,"评论 "+r.cid].join(" · ");
 const body=node("div",r.body||"无文字内容","comment-body");body.dir="auto";
 el("restoreBody").replaceChildren(body);appendCard(el("restoreBody"),r.card);
 el("restoreWarning").textContent="恢复后，其他人将可以看到这条评论。仅放行本条当前内容，域名 "+r.domain+" 仍按白名单规则处理。";
 el("restoreDialog").showModal()
}
el("cancelRestore").onclick=()=>el("restoreDialog").close();
el("confirmRestore").onclick=async()=>{
 const {lane,account,cid,ticket}=selected;
 if(sending.has(ticket))return;
 sending.add(ticket);el("restoreDialog").close();renderRows();
 const msg=el("actionMessage");msg.hidden=true;
 try{
  await api("restore",{lane,account,cid,ticket});
  const row=state.lanes[lane].rows.find(v=>v.ticket===ticket);
  if(row)Object.assign(row,{state:"restoring",reason:"queued",ticket:null,updated:state.now})
 }catch(e){
  msg.textContent="评论 "+cid+" · "+e.message+" 请核对最新状态。";msg.hidden=false
 }finally{
  sending.delete(ticket);renderRows();scheduleCheck()
 }
};
function scheduleCheck(){
 clearTimeout(pollTimer);
 pollTimer=setTimeout(async()=>{
  try{
   const next=await api("status");
   if(dirty)next.config=state.config;
   state=next;draw()
  }catch(e){el("actionMessage").textContent=e.message;el("actionMessage").hidden=false}
 },3000)
}
function renderRows(){
 const rows=el("rows"),errors=el("problems"),all=[],filter=el("filter").value;
 rows.replaceChildren();errors.replaceChildren();
 for(const [lane,v] of Object.entries(state.lanes)){
  if(filter&&lane!==filter)continue;
  for(const r of v.rows||[])all.push({...r,lane});
  for(const r of v.problems||[]){
   const why=readIssue(lane,r.error);
   errors.append(node("p",[labels[lane],r.account,why===r.error?why:why+" ("+r.error+")",date(r.at)].join(" · ")))
  }
 }
 el("summary").textContent="账号异常样本（"+errors.childElementCount+"）";
 for(const r of all.sort((a,b)=>b.updated-a.updated).slice(0,80)){
  const tr=node("tr","");
  for(const v of [date(r.updated),labels[r.lane],r.account,r.cid])tr.append(node("td",v));
  const op=node("td",""),result=node("td",outcome(r));
  if(r.state==="restored")result.className="restored";
  if(r.state==="verified"&&r.reason?.startsWith("restore_"))result.className="restore-failed";
  if(state.admin&&r.state==="verified"&&r.ticket){
   const b=node("button",sending.has(r.ticket)?"提交中":"恢复","btn btn-secondary btn-sm restore");
   b.disabled=sending.has(r.ticket);b.onclick=()=>askRestore(r);op.append(b)
  }else op.append(node("small","—"));
  tr.append(commentCell(r),node("td",r.domain),result,op);
  Array.from(tr.cells).forEach((td,i)=>td.dataset.label=rows.closest("table").tHead.rows[0].cells[i].textContent);
  rows.append(tr)
 }
 if(!rows.children.length){const tr=node("tr",""),td=node("td","暂无处置记录");td.colSpan=8;tr.append(td);rows.append(tr)}
 measure();
 if(all.some(r=>r.state==="restoring"&&state.now-r.updated<35))scheduleCheck()
}
new ResizeObserver(measure).observe(el("rows"));
function edit(){
 dirty=el("names").value.trim()!==state.config.domains.join("\n");
 el("undo").disabled=el("save").disabled=!dirty;
 el("count").textContent="已保存 "+state.config.domains.length+" 个域名"+(dirty?" · 有未保存修改":"");
 el("result").textContent="";el("verdict").textContent=""
}
function reset(){el("names").value=state.config.domains.join("\n");edit()}
function draw(){
 const c=state.config;
 el("body").hidden=false;
 el("since").textContent="仅巡检 AI 后台发布成功的帖子。检查北京时间 "+date(c.start)+" 以来的新评论和回复，包括老帖及旧评论下的新回复。YouTube 保留自营首评。";
 el("version").textContent="版本 "+c.version+" · "+(c.by||"系统")+" · "+date(c.updated);
 el("names").readOnly=!state.admin;
 for(const key of ["controls","preview","activity"])el(key).hidden=!state.admin;
 el("platforms").replaceChildren();
 for(const [lane,label] of Object.entries(labels)){
  const v=state.lanes[lane],box=node("article",""),head=node("div","","line"),n=v.totals||{};
  const busy=!v.heartbeat||state.now-v.heartbeat>120||v.fault,missing=v.waiting&&!v.accounts,errors=(v.visited||0)-(v.ok||0);
  const missingLabel=lane==="tt"?"缺少评论权限":"待重新授权";
  const msg=busy?"状态待查":missing?missingLabel:errors?"部分异常":!v.accounts?"暂无账号":v.visited<v.accounts?"首轮巡检":v.waiting?"部分待授权":"巡检中";
  head.append(node("h3",label),node("span",msg,"pill"+(busy||v.waiting||errors?" caution":"")));
  box.append(head,node("b",v.heartbeat?String(n.verified||0):"—"),node("small","累计确认屏蔽（含历史记录）"));
  box.append(node("p","巡检成功 "+(v.ok||0)+" / "+((v.accounts||0)+(v.waiting||0))+" 个账号"+(errors?" · "+errors+" 异常":"")));
  if(lane!=="fb"&&v.ai_scope){
   const s=v.ai_scope;
   box.append(node("p","AI 发布回执已匹配 "+(s.posts+s.waiting_posts).toLocaleString("zh-CN")+" 个帖子 ID"+(s.waiting_posts?"，其中 "+s.waiting_posts.toLocaleString("zh-CN")+" 个待账号授权":"")));
   if(v.visited)box.append(node("p","各账号最近一次已查评论区合计 "+s.checked.toLocaleString("zh-CN")+" 帖"));
   if(s.unresolved)box.append(node("p","另有 "+s.unresolved+" 条原回执缺帖子 ID"+(s.resolved?"，巡检回查已补到 "+s.resolved+" 帖":"，仅按原发布编号回查")));
   if(s.disabled)box.append(node("p",s.disabled+" 个视频已关闭评论"));
  }
  if(lane==="fb"&&v.cycle){
   const r=v.cycle;
   if(v.ai_scope)box.append(node("p","仅巡检 AI 后台发布的帖子 · 发布回执 "+v.ai_scope.receipts.toLocaleString("zh-CN")+" 条 · 已核实存活 "+v.ai_scope.posts.toLocaleString("zh-CN")+" 帖"));
   box.append(node("p","近 15 分钟已检查 "+r.checked+" / "+v.accounts+" 个主页，成功 "+r.successful+" 个"));
   box.append(node("p","在查 "+v.running+" · 并发上限 "+r.cap+" · 本次启动后限流 "+r.limits+" 次"));
   if(r.grouped)box.append(node("p","本次启动后批量读取主页授权信息 "+r.grouped.toLocaleString("zh-CN")+" 页次"));
  }
  if(errors){
   const unit=lane==="fb"?"个主页":lane==="youtube"?"个频道":"个账号";
   for(const [label,count] of errorCounts(lane,v))box.append(node("p",label+" · "+count+" "+unit));
   if(lane==="youtube"&&state.admin){
    for(const p of v.problems||[])if(p.error==="youtube.force-ssl")box.append(node("small","待重新授权的频道 "+p.account))
   }
  }
  box.append(node("p","待核实 "+((n.pending||0)+(n.accepted||0))+" · 处置失败 "+(n.failed||0)));
  if(lane==="fb"&&v.heartbeat){
   const roots=n.own_comment||0,replies=n.own_reply||0;
   box.append(node("p","自营评论已保留 "+(roots+replies)+" 条 · 顶层 "+roots+" · 回复 "+replies));
   box.append(node("small","仅统计含名单外链接的主页自发评论和回复。"));
  }
  if(n.restored||n.restoring)box.append(node("p","手动恢复 "+(n.restored||0)+" · 恢复待核实 "+(n.restoring||0)));
  if(v.review_error)box.append(node("p","评论原文暂不可用，请稍后刷新。","restore-failed"));
  box.append(node("p",v.fault||("最近巡检 "+date(v.last))));
  if(lane==="fb"&&state.admin&&v.grant913){
   const a=v.grant913,n=a.counts,waiting=(n.ready||0)+(n.retry||0);
   const title={cooldown:"等待单页试授权",active:"分批授权",paused:"已暂停",complete:"已处理完毕",assets:"等待主页分配"}[a.phase]||"待核实";
   box.append(node("hr",""),node("strong",(a.operators?"主页轮询授权":"913 主页授权")+" · "+title));
   if(a.operators){
    if(a.issuers){
     box.append(node("p","发起管理员 "+a.issuers.join("、")));
     for(const [id,h] of Object.entries(a.writer_holds||{}))box.append(node("p","管理员 "+id+" 暂停，最早 "+date(h.next)+(h.assignment?" 复测原主页":" 复核管理员权限")));
     const unavailable=Object.keys(a.writer_errors||{}).filter(id=>!a.writer_holds?.[id]);
     if(unavailable.length)box.append(node("p","本批无法使用的管理员 "+unavailable.join("、")));
    }
    box.append(node("p","接收账号 "+a.operators.join("、")+" · 每 "+(a.interval/60)+" 分钟合计最多 "+a.limit+" 个主页 · 间隔至少 "+a.gap+" 秒"));
    if(Object.keys(a.unavailable||{}).length)box.append(node("p","接收账号暂不可用 "+Object.keys(a.unavailable).join("、")));
    if(v.ai_scope)box.append(node("p","授权后已补扫 "+(v.ai_scope.rescanned||0)+" 个主页 · "+(v.ai_scope.rescan_posts||0).toLocaleString("zh-CN")+" 帖 · "+(v.ai_scope.rescan_comments||0).toLocaleString("zh-CN")+" 条评论和回复"));
   }
   box.append(node("p","共享队列累计验证可读 "+(n.granted||0)+" · 待授权 "+waiting+" · 等待资产 "+(n.outside||0)));
   if(n.pending||n.review||n.resolved||n.revoked)box.append(node("p","待回查 "+((n.pending||0)+(n.review||0))+" · 已恢复或跳过 "+((n.resolved||0)+(n.revoked||0))));
   if(a.next&&a.phase!=="complete")box.append(node("p",(a.phase==="cooldown"?"最早试授权 ":"下次检查 ")+date(a.next)));
   if(a.reason)box.append(node("p","上次授权检查异常 · "+(/^graph_\d+_4_/.test(a.reason)?"Meta 应用限流（代码 4）":a.reason)));
  }
  if(v.sweep){
   const h=v.sweep,j=h.counts,sum=Object.values(j).reduce((s,v)=>s+v,0);
   box.append(node("hr",""),node("strong","原范围历史补扫 · 已扫完 "+h.posts.toLocaleString("zh-CN")+" 个帖子"));
   box.append(node("p","已扫帖子内 "+h.comments.toLocaleString("zh-CN")+" 条评论和回复"));
   box.append(node("p","账号完成 "+(j.done||0)+" / "+sum+" · 部分完成 "+(j.partial||0)+" · 异常 "+(j.error||0)));
   if(j.queued||j.running||j.quota)box.append(node("p","排队 "+(j.queued||0)+" · 处理中 "+(j.running||0)+" · 等待额度 "+(j.quota||0)));
   else box.append(node("small","历史结果截至 "+date(h.updated)+"，与当前巡检分别统计。"));
  }
  if(v.waiting&&lane==="tt"){
   const a=node("a",v.waiting+" 个账号待补评论权限 ↗");a.href="/tt-accounts.html#comment-auth";
   box.append(a,node("p","请由原授权人选择“授权发布和评论”。仅发布可沿用原授权。"))
  }else if(v.waiting){
   const a=node("a",v.waiting+" 个账号待重新授权 ↗");a.href=lane==="x"?"/x-accounts.html":"/tt-accounts.html";box.append(a)
  }
  el("platforms").append(box)
 }
 if(!dirty)reset();
 if(state.admin)renderRows();else{el("rows").replaceChildren();el("problems").replaceChildren();el("restoreDialog").close()}
}
async function refresh(){
 try{
  auth=await (await fetch("/api/ui/topbar",{credentials:"same-origin",cache:"no-store"})).json();
  UiTopbar.render({auth,userCard:"#userCard",authButton:"#authButton",refreshButton:"#refresh",onRefresh:()=>{dirty=false;refresh()}});
  void QuickNav.render({container:"#quickNav",auth,activeKey:"commentWatch"});
  if(!auth.user)throw Error("请先使用飞书登录。");
  const s=await api("status");if(!dirty||!state)state=s;else state={...s,config:state.config};
  el("notice").hidden=true;draw()
 }catch(e){el("body").hidden=true;el("notice").hidden=false;el("notice").textContent=e.message;el("since").textContent="评论巡检与域名白名单"}
}
el("authButton").onclick=()=>UiTopbar.handleAuthAction({auth});
el("names").oninput=edit;el("undo").onclick=reset;el("filter").onchange=renderRows;
el("save").onclick=async()=>{
 const domains=el("names").value;
 if(!domains.trim()&&!confirm("清空后，其他用户带链接的新评论和回复都会被屏蔽。确认保存？"))return;
 el("save").disabled=true;
 try{const s=await api("rules",{domains,version:state.config.version});
 state.config=s.config;dirty=false;draw();el("result").textContent="白名单已更新。"}
 catch(e){el("result").textContent=e.message;el("save").disabled=false}
};
el("test").onclick=async()=>{
 try{const r=await api("check",{domains:el("names").value,text:el("sample").value});el("verdict").textContent=r.blocked.length?"会屏蔽 · "+r.blocked.join("、"):r.hosts.length?"会放行 · "+r.hosts.join("、"):"未识别到链接"}
 catch(e){el("verdict").textContent=e.message}
};
refresh();setInterval(()=>{if(!document.hidden&&!dirty&&!el("restoreDialog").open)refresh()},60000)
})();
