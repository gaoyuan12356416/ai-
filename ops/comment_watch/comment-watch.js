(()=>{
"use strict";
const el=id=>document.getElementById(id);
const labels={fb:"Facebook",youtube:"YouTube",tt:"TikTok",x:"X"};
const status={verified:"已确认屏蔽",pending:"待核实",accepted:"已受理，待回查",failed:"失败",skipped:"已处理或放行"};
let auth={},state,dirty=false;
function node(tag,text,cls){const n=document.createElement(tag);n.textContent=text;if(cls)n.className=cls;return n}
function date(t){return t?new Date(t*1000).toLocaleString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false}):"尚未完成"}
async function api(path,body){
 const res=await fetch("/api/comment-watch/"+path,{credentials:"same-origin",cache:"no-store",...(body?{method:"POST",headers:{"Content-Type":"application/json","X-Comment-Watch":"1"},body:JSON.stringify(body)}:{})});
 const data=await res.json();if(!res.ok)throw Error(data.error||"读取失败");return data
}
function renderRows(){
 const rows=el("rows"),errors=el("problems"),all=[],filter=el("filter").value;
 rows.replaceChildren();errors.replaceChildren();
 for(const [lane,v] of Object.entries(state.lanes)){
  if(filter&&lane!==filter)continue;
  for(const r of v.rows||[])all.push({...r,lane});
  for(const r of v.problems||[])errors.append(node("p",[labels[lane],r.account,r.error,date(r.at)].join(" · ")));
 }
 el("summary").textContent="账号异常样本（"+errors.childElementCount+"）";
 for(const r of all.sort((a,b)=>b.updated-a.updated).slice(0,80)){
  const tr=node("tr","");
  for (const v of [date(r.updated),labels[r.lane],r.account,r.cid,r.domain,(status[r.state]||r.state)+(r.reason&&r.state==="failed"?" · "+r.reason:"")])tr.append(node("td",v));
  rows.append(tr)
 }
 if(!rows.children.length){const tr=node("tr",""),td=node("td","暂无处置记录");td.colSpan=6;tr.append(td);rows.append(tr)}
}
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
 el("since").textContent="仅处理北京时间 "+date(c.start)+" 起发表的评论和回复，包括老帖下的新回复。";
 el("version").textContent="版本 "+c.version+" · "+(c.by||"系统")+" · "+date(c.updated);
 el("names").readOnly=!state.admin;
 for(const key of ["controls","preview","activity"])el(key).hidden=!state.admin;
 el("platforms").replaceChildren();
 for(const [lane,label] of Object.entries(labels)){
  const v=state.lanes[lane],box=node("article",""),head=node("div","","line"),n=v.totals||{};
  const busy=!v.heartbeat||state.now-v.heartbeat>120||v.fault,missing=v.waiting&&!v.accounts,errors=(v.visited||0)-(v.ok||0);
  const msg=busy?"状态待查":missing?"待重新授权":errors?"部分异常":!v.accounts?"暂无账号":v.visited<v.accounts?"首轮巡检":"巡检中";
  head.append(node("h3",label),node("span",msg,"pill"+(busy||missing||errors?" caution":"")));
  box.append(head,node("b",v.heartbeat?String(n.verified||0):"—"),node("small","已确认屏蔽"));
  box.append(node("p","巡检成功 "+(v.ok||0)+" / "+(v.accounts||0)+" 个账号 · "+errors+" 异常"));
  box.append(node("p","待核实 "+((n.pending||0)+(n.accepted||0))+" · 处置失败 "+(n.failed||0)));
  box.append(node("p",v.fault||("最近巡检 "+date(v.last))));
  if(v.waiting){
   const a=node("a",v.waiting+" 个账号待重新授权 ↗");a.href=lane==="x"?"/x-accounts.html":"/tt-accounts.html";box.append(a)
  }
  el("platforms").append(box)
 }
 if(!dirty)reset();renderRows()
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
 if(!domains.trim()&&!confirm("清空后，所有带链接的新评论都会被屏蔽。确认保存？"))return;
 el("save").disabled=true;
 try{const s=await api("rules",{domains,version:state.config.version});
 state.config=s.config;dirty=false;draw();el("result").textContent="白名单已更新。"}
 catch(e){el("result").textContent=e.message;el("save").disabled=false}
};
el("test").onclick=async()=>{
 try{const r=await api("check",{domains:el("names").value,text:el("sample").value});el("verdict").textContent=r.blocked.length?"会屏蔽 · "+r.blocked.join("、"):r.hosts.length?"会放行 · "+r.hosts.join("、"):"未识别到链接"}
 catch(e){el("verdict").textContent=e.message}
};
refresh();setInterval(()=>{if(!document.hidden&&!dirty)refresh()},60000)
})();
