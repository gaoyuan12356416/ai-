(()=>{
"use strict";
const el=id=>document.getElementById(id);
const labels={fb:"Facebook",youtube:"YouTube",tt:"TikTok",x:"X"};
const status={verified:"已确认隐藏",pending:"待核实",accepted:"已受理，待回查",failed:"失败",skipped:"已处理或放行",restoring:"恢复中",restored:"已手动恢复",own_comment:"自营评论已保留",own_reply:"自营回复已保留"};
const expanded=new Set(),sending=new Set();
let selected,pollTimer;
let auth={},state,dirty=false,page=1,sequence=0;
function node(tag,text,cls){const n=document.createElement(tag);n.textContent=text;if(cls)n.className=cls;return n}
function date(t){return t?new Date(t*1000).toLocaleString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false}):"尚未完成"}
async function api(path,body){
 const res=await fetch((["rules","check"].includes(path)?"/api/comment-watch/":"/api/fb-ad-comments/")+path,{credentials:"same-origin",cache:"no-store",...(body?{method:"POST",headers:{"Content-Type":"application/json","X-Comment-Watch":"1"},body:JSON.stringify(body)}:{})});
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
function edit(){
 dirty=el("names").value.trim()!==state.config.domains.join("\n");
 el("undo").disabled=el("save").disabled=!dirty;
 el("count").textContent="已保存 "+state.config.domains.length+" 个域名"+(dirty?" · 有未保存修改":"");
 el("result").textContent="";el("verdict").textContent=""
}
function reset(){el("names").value=state.config.domains.join("\n");edit()}

const productNames={"1479":"DramaWave","979":"FreeReels"};
const num=x=>Number(x||0).toLocaleString("zh-CN");
const human=k=>({missing_pages_read_user_content:"缺少评论读取权限",no_page_authorization:"缺少主页授权",no_ad_authorization:"缺少广告授权",missing_story:"缺少可核对的帖子",ad_identity:"广告归属未核实",story_unavailable:"无法读取帖子或主页不匹配",comments_unavailable:"评论暂不可读",readonly_source:"投放库读取失败",limited:"平台限速", "http_400:190":"授权失效","http_400:10":"平台拒绝读取","http_400:200":"主页权限不足"}[k]||k);
function product(key,v){
 const card=node("article",""),header=node("div","","line"),title=node("div","","product-title");
 card.style.setProperty("--accent",key==="1479"?"#315fde":"#078271");
 title.append(node("i","","brand-dot"),node("h2",productNames[key]));
 header.append(title,node("small",num(v.pages)+" 个主页"));
 const metrics=node("div","","metrics"),e=v.events;
 for(const [name,value] of [["有消耗广告",v.ads],["已扫帖子",v.done],["已确认隐藏",e.verified]]){
  const block=node("div","","metric");block.append(node("small",name),node("b",num(value)));metrics.append(block)
 }
 const progress=node("div","","progress"),bar=node("span");
 bar.style.width=(v.posts?100*v.done/v.posts:0)+"%";progress.append(bar);
 const line=node("div","","line");
 line.append(node("small","已完成首次扫描 "+num(v.done)+" / "+num(v.posts)+" 帖"),node("small","近 15 分钟成功 "+num(v.live)+" 帖"));
 const desc=node("p","广告已匹配 "+num(v.mapped)+" · 待核对 "+num(v.waiting)+" · 异常 "+num(v.errors));
 const foot=node("div","","line foot");
 const needs=(e.accepted||0)+(e.pending||0)+(e.restoring||0);
 foot.append(node("small","累计读取 "+num(v.reads)+" 条次 · 已恢复 "+num(e.restored)+" · 待核实 "+num(needs)+" · 失败 "+num(e.failed)));
 if(v.affected){
  const b=node("button",num(v.affected)+" 个主页异常","expand warn");
  b.onclick=()=>{el("coverage").open=true;el("coverage").scrollIntoView({block:"start"})};foot.append(b)
 }
 card.append(header,metrics,line,progress,desc,foot);return card
}
function coverage(){
 const {health:h,now,products,at}=state,worker=h.worker;
 const running=worker&&now-worker.stamp<100,holding=running&&worker.hold>now;
 const days=Object.keys(h).filter(k=>k.startsWith("day:")),complete=days.filter(k=>h[k].finished).length;
 let message=running?(holding?"限速等待中":"自动巡检中"):"巡检心跳待确认";
 if(state.fault)message="统计刷新异常";
 el("pulse").textContent=message;
 el("pulse").classList.toggle("caution",!running||holding||!!state.fault);
 el("stamp").textContent="统计更新 "+(at?date(at):"计算中")+" · "+(complete<4?"正在建立广告清单":"持续更新广告清单");
 el("since").textContent="投放统计日 "+state.start+" 至 "+state.end+" · 自动隐藏历史及新增评论中的名单外链接";
 el("products").replaceChildren();el("issues").replaceChildren();
 for(const k of ["1479","979"]){
  const v=products[k];if(!v)continue;
  el("products").append(product(k,v));
  const box=node("div","","issues");box.append(node("strong",productNames[k]));
  box.append(node("p","异常主页 "+num(v.affected)+" · 由社媒巡检处理 "+num(v.shared)+" 帖"));
  for(const [error,n] of Object.entries(v.failures))box.append(node("p",human(error)+" · "+num(n)+" 条广告"));
  for(const p of v.problems)box.append(node("p",p.page+" · "+human(p.error)+" · "+num(p.n)+" 帖"));
  el("issues").append(box)
 }
 let info=days.sort().reverse().map(k=>k.slice(9)+" 已查 "+num(h[k].n)+" 条"+(h[k].finished?" · 已完成首轮":" · 扫描中"));
 for(const [key,name] of [["source","广告清单"],["mapping","帖子核对"]])if(h[key]?.error)info.unshift(name+"异常 · "+human(h[key].error));
 el("discovery").textContent=info.join("　");
 const grants=h.grants,detail=el("grantLine");
 let extra="";
 if(detail)detail.hidden=!grants;
 if(grants&&detail){
  const c=grants.counts,hold=grants.phase==="cooldown",paused=grants.phase==="paused";
  const label=hold?"授权冷却中":paused?"授权已暂停":grants.phase==="complete"?"授权队列已完成":"分批核对授权";
  extra=" · "+label;
  const next=grants.next&&!paused?" · "+(hold?"最早单页复测 ":"下次检查 ")+date(grants.next):"";
  const held=Object.entries(grants.holds||{}).map(([a,ts])=>a+" 号冷却中，最早 "+date(ts)+" 单页复测");
  const admins=grants.issuers?.length?"发起管理员 "+grants.issuers.join("、")+"。":"";
  for(const [id,h] of Object.entries(grants.writer_holds||{}))held.push("管理员 "+id+" 暂停，最早 "+date(h.next)+(h.assignment?" 复测原主页":" 复核管理员权限"));
  const unavailable=Object.keys(grants.writer_errors||{}).filter(id=>!grants.writer_holds?.[id]);
  if(unavailable.length)held.push("本批无法使用的管理员 "+unavailable.join("、"));
  const operatorInfo=grants.operators?.length?admins+"接收账号 "+grants.operators.join("、")+"。"+(held.length?held.join("。")+"。":""):"";
  detail.textContent=operatorInfo+"本批主页 "+num(grants.shared+grants.extra)+" 个，沿用原队列 "+num(grants.shared)+"，新加入 "+num(grants.extra)+"。"
    +"待申请或检查 "+num((c.ready||0)+(c.retry||0))+" · 有授权回执 "+num(c.granted)
    +" · 原请求待回查 "+num((c.pending||0)+(c.review||0))+" · 待核实资产关系 "+num(c.outside)
    +" · 已有权限 "+num(c.resolved)+" · 已停用 "+num(c.revoked)+next
    +(hold?"。Meta 曾限制权限分配，实际恢复以单页授权和评论读取成功为准。":"。")
    +"授权进度按主页去重，广告帖读取结果以上方产品统计为准。"
 }
 el("scopeTitle").textContent="投放范围与主页权限"+extra+" · "+complete+" / 4 个统计日完成首轮清单读取"
}
function renderRows(){
 const act=state.activity;if(!act)return;
 const rows=el("rows");rows.replaceChildren();el("total").textContent=num(act.total)+" 条";
 for(const item of act.rows){
  const r={...item,lane:"fb"},tr=node("tr"),id=node("td",r.account),scope=node("td"),action=node("td");
  const stamp=node("td",date(r.updated));stamp.title="评论时间 "+date(r.published);
  const more=node("details"),first=r.ads[0];
  scope.append(node("strong",[...new Set(r.ads.map(a=>productNames[a.brand]))].join(" / ")||"历史记录"));
  more.append(node("summary",(first?.ad||"查看来源")+(r.ads.length>1?" 等 "+r.ads.length+" 条":"")));
  more.append(node("small","帖子 "+r.post));
  for(const a of r.ads)more.append(node("small",a.ad+" · "+a.acct+" · 优化师 "+a.buyer+(a.current?"":" · 历史关联")));
  scope.append(more);id.append(node("small",(r.parent?"回复 ":"评论 ")+r.cid.replace("_","_\u200b")));
  action.append(node("span",outcome(r),r.state==="verified"&&!r.reason?"pill":r.state==="restored"?"restored":""));
  if(r.state==="verified"&&r.ticket){
   const b=node("button","恢复","btn btn-secondary btn-sm restore");
   b.disabled=sending.has(r.ticket);b.onclick=()=>askRestore(r);action.append(b)
  }
  tr.append(stamp,scope,id,commentCell(r),node("td",r.domain),action);
  Array.from(tr.cells).forEach((td,i)=>td.dataset.label=rows.closest("table").tHead.rows[0].cells[i].textContent);
  rows.append(tr)
 }
 if(!rows.children.length){
  const tr=node("tr"),td=node("td",act.total?"本页没有记录，请返回上一页":"当前条件下暂无处置记录","blank");
  td.colSpan=6;tr.append(td);rows.append(tr)
 }
 el("page").textContent=act.page+" / "+Math.max(1,Math.ceil(act.total/act.size));
 el("previous").disabled=act.page===1;el("next").disabled=act.page*act.size>=act.total;
 measure();
 if(act.rows.some(r=>r.state==="restoring"&&state.now-r.updated<120))scheduleCheck()
}
function scheduleCheck(){clearTimeout(pollTimer);pollTimer=setTimeout(()=>refresh(),3500)}
function draw(){
 el("body").hidden=false;coverage();
 const c=state.config;
 el("version").textContent=c.domains.join("  ·  ")||"未设置域名";
 el("names").readOnly=!state.admin;
 for(const id of ["preview","controls","activity"])el(id).hidden=!state.admin;
 if(!dirty)reset();
 if(state.admin)renderRows();else{el("rows").replaceChildren();el("restoreDialog").close()}
}
async function refresh(login=false){
 const seq=++sequence;
 try{
  if(login){
   auth=await (await fetch("/api/ui/topbar",{cache:"no-store"})).json();
   UiTopbar.render({auth,userCard:"#userCard",authButton:"#authButton",refreshButton:"#refresh",onRefresh:()=>refresh(true)});
   void QuickNav.render({container:"#quickNav",auth,activeKey:"fbAdComments"});
   if(!auth.user)throw Error("请先使用飞书登录。")
  }
  const filters=new URLSearchParams({brand:el("brandFilter").value,status:el("statusFilter").value,q:el("query").value,page});
  const next=await api("status?"+filters);
  if(seq!==sequence)return;
  if(dirty&&state&&next.admin)next.config=state.config;
  state=next;el("notice").hidden=true;draw()
 }catch(e){
  if(seq!==sequence)return;
  el("body").hidden=true;el("notice").hidden=false;el("notice").textContent=e.message;
  el("since").textContent="FB 投放评论巡检";el("restoreDialog").close()
 }
}
el("authButton").onclick=()=>UiTopbar.handleAuthAction({auth});
el("names").oninput=edit;el("undo").onclick=reset;
el("cancelRestore").onclick=()=>el("restoreDialog").close();
el("confirmRestore").onclick=async()=>{
 const {account,cid,ticket}=selected;
 if(sending.has(ticket))return;
 sending.add(ticket);el("restoreDialog").close();renderRows();
 const msg=el("actionMessage");msg.hidden=true;
 try{await api("restore",{account,cid,ticket});await refresh();scheduleCheck()}
 catch(e){msg.hidden=false;msg.textContent=e.message}
 finally{sending.delete(ticket);renderRows()}
};
el("brandFilter").onchange=el("statusFilter").onchange=()=>{page=1;refresh()};
el("filters").onsubmit=e=>{e.preventDefault();page=1;refresh()};
el("previous").onclick=()=>{if(page>1)page--;refresh()};el("next").onclick=()=>{page++;refresh()};
new ResizeObserver(measure).observe(el("rows"));
el("save").onclick=async()=>{
 const domains=el("names").value;
 if(!confirm(domains.trim()?"保存会同时更新社媒和 FB 投放的白名单。确认保存？":"清空会同时影响社媒和 FB 投放，其他用户的所有含链接评论都会被隐藏。确认清空？"))return;
 el("save").disabled=true;
 try{const s=await api("rules",{domains,version:state.config.version});
 state.config=s.config;dirty=false;draw();el("result").textContent="白名单已更新。"}
 catch(e){el("result").textContent=e.message;el("save").disabled=false}
};
el("test").onclick=async()=>{
 try{const r=await api("check",{domains:el("names").value,text:el("sample").value});el("verdict").textContent=r.blocked.length?"会屏蔽 · "+r.blocked.join("、"):r.hosts.length?"会放行 · "+r.hosts.join("、"):"未识别到链接"}
 catch(e){el("verdict").textContent=e.message}
};

refresh(true);setInterval(()=>{if(!document.hidden&&!el("restoreDialog").open&&!el("rows").querySelector("details[open]"))refresh()},45000)
})();
