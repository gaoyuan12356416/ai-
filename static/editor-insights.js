(() => {
"use strict";
const $ = id => document.getElementById(id);
const make = (tag,text,cls) => {
  const el=document.createElement(tag);
  if(text!=null) el.textContent=text;
  if(cls) el.className=cls;
  return el;
};
const btn=(text,fn,cls="")=>{const b=make("button",text,cls);b.type="button";b.onclick=fn;return b;};
const money=new Intl.NumberFormat("en-US",{minimumFractionDigits:2,maximumFractionDigits:2});
const count=new Intl.NumberFormat("en-US");
const metrics={produced:"制作数",paid:"消耗素材数",running:"跑量素材数",hot:"爆款素材数",spent:"花费 ($)",income:"D0 收入 ($)",roas:"D0 ROAS",violations:"FB 违规次数"};
const tooltips={produced:"创建期内的所有素材，含未投放",paid:"统计期内正消耗素材去重",running:"截至数据日累计消耗 > $1,000，含爆款",hot:"截至数据日累计消耗 > $10,000",roas:"D0 收入合计 / 花费合计",violations:"按素材关联的 FB 违规事件计数"};
const apiRoot="/api/editor-insights/";
let auth={},meta,result,sort="spent",desc=true,page=1,active=null,loading=false,replacing=0,revision=0,seq=0;
const opened=new Set(),picks={};
const textKeys=["from","to","madeFrom","madeTo","series","content","words","title","tag","group","dataType","compare"];
const iso=d=>d.toISOString().slice(0,10);
const datecn=s=>String(s||"").replace("T"," ");
const warning=text=>{$("error").textContent=text;$("error").hidden=!text;};
const hideReport=text=>{$("access").textContent=text;$("access").hidden=false;$("workspace").hidden=true;};
async function request(route,body){
  const res=await fetch(route.startsWith("/")?route:apiRoot+route,{
    credentials:"same-origin",cache:"no-store",
    ...(body?{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)}:{})
  });
  if(res.ok && route==="export") return res.blob();
  const data=await res.json().catch(()=>({error:"服务暂时不可用，请稍后重试"}));
  if(!res.ok || data.error){
    if([401,403].includes(res.status) && !route.startsWith("membership")) hideReport(data.error);
    throw new Error(data.error||"查询暂不可用");
  }
  return data;
}
function closePicker(){if(active){active.menu.hidden=true;active.button.setAttribute("aria-expanded","false");active=null;}}
function picker(id,items){
  const root=$(id),label=root.dataset.label;
  const selected=picks[id]?.selected||new Set();
  const source=new Map(items);
  const button=btn("",open,"choice"),caption=make("span");
  button.setAttribute("aria-label",label+"，多选");button.setAttribute("aria-expanded","false");
  button.append(caption);
  const menu=make("div",null,"dropdown"),search=make("input"),list=make("div",null,"picks"),footer=make("footer");
  menu.hidden=true;search.type="search";search.placeholder="搜索"+label;search.setAttribute("aria-label","搜索"+label);
  function refresh(){
    const values=[...selected].map(v=>source.get(v)||v);
    caption.textContent=values.length?values[0]+(values.length>1?" 等 "+values.length+" 项":""):"全部";
    caption.className=values.length?"":"placeholder";
    button.classList.toggle("active",!!values.length);
    button.title=values.join("、")||"全部"+label;
  }
  function visible(){const term=search.value.trim().toLowerCase();return items.filter(([k,v])=>(k+" "+v).toLowerCase().includes(term));}
  function draw(){
    const fragment=document.createDocumentFragment();
    const available=visible();
    if(!available.length) fragment.append(make("p","未找到匹配项","muted"));
    for(const [key,name] of available){
      const row=make("label"),box=make("input");box.type="checkbox";box.checked=selected.has(key);
      box.onchange=()=>{if(box.checked) selected.add(key);else selected.delete(key);refresh();};
      row.append(box,make("span",name));fragment.append(row);
    }
    list.replaceChildren(fragment);
  }
  function open(){
    if(active?.menu===menu){closePicker();return;}
    closePicker();active={button,menu};button.setAttribute("aria-expanded","true");
    search.value="";draw();menu.hidden=false;menu.classList.remove("right","up");
    const rect=menu.getBoundingClientRect();
    if(rect.right>innerWidth-8)menu.classList.add("right");
    if(rect.bottom>innerHeight-8 && root.getBoundingClientRect().top>rect.height+10)menu.classList.add("up");
    search.focus({preventScroll:true});
  }
  search.oninput=draw;
  search.onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();const a=visible();if(a.length===1)selected.add(a[0][0]);refresh();closePicker();}};
  footer.append(btn("选中匹配",()=>{visible().forEach(([k])=>selected.add(k));draw();refresh();},"link"),
    btn("清空",()=>{selected.clear();draw();refresh();},"link"),btn("完成",closePicker,"primary"));
  menu.append(search,list,footer);root.replaceChildren(make("span",label),button,menu);
  picks[id]={selected,refresh};refresh();
}
function initOptions(){
  closePicker();
  const pairs=arr=>arr.map(x=>[x,x]);
  const people=ids=>ids.map(id=>[id,(meta.users[id]||"未知")+" · "+id]).sort((a,b)=>a[1].localeCompare(b[1],"zh"));
  picker("editors",people(meta.editors));
  picker("teams",pairs(meta.teams));
  for(const id of ["products","languages","apps","events"]) picker(id,pairs(meta[id]));
  picker("platforms",Object.entries(meta.platforms));
  const staff=people(Object.keys(meta.users).filter(id=>id!=="0"));
  for(const id of ["op","owner"]) picker(id,staff);
  picker("optimizers",people(meta.optimizers));
  picker("rounds",Object.entries({0:"未设置",1:"首发",2:"二轮",100:"FreeReels 首发"}));
  picker("statuses",Object.entries({"-2":"已删除","-1":"已下架",1:"未上架",2:"待上架",3:"已上架",4:"待下架"}));
  picker("adtypes",[["0","新增"],["1","再营销"]]);
  $("manage").hidden=!meta.admin;
  if(meta.admin){
    const current=$("person").value;
    $("person").replaceChildren(...people(meta.editors.filter(id=>id!=="0"&&meta.users[id])).map(([id,n])=>new Option(n,id)));
    if(current)$("person").value=current;
    $("teamNames").replaceChildren(...meta.teams.map(t=>new Option(t,t)));
  }
  if(!$("types").childElementCount){
    for(const type of meta.types){
      const label=make("label"),check=make("input");
      check.type="checkbox";check.value=type;check.checked=true;
      check.onchange=()=>{if(!types().length){check.checked=true;warning("请保留至少一种明细分类。");return;}warning("");render();};
      label.append(check,make("span",type));$("types").append(label);
    }
  }
  const messages=[];
  if(meta.stale||meta.status.ok===false)messages.push("本轮数据尚未更新，当前展示最近一次成功结果，更新于 "+datecn(meta.updated)+"。");
  if(meta.sync.stale)messages.push("飞书同步异常，沿用 "+datecn(meta.sync.checked)+" 的分组记录。");
  if(meta.sync.unmatched)messages.push("有 "+meta.sync.unmatched+" 条飞书姓名无法唯一匹配，待管理员核实。");
  $("notice").hidden=!messages.length;$("notice").textContent=messages.join("\n");
  $("asof").classList.toggle("stale",!!messages.length);
  const split=meta.split;
  $("splitNote").textContent=split?"旧口径可查 "+split.start+" 至 "+split.end:"正在导入历史新增和再营销数据，可先查统一口径。";
  Array.from($("dataType").options).slice(1).forEach(o=>o.disabled=!split);
  $("syncInfo").textContent="飞书最近同步 "+(datecn(meta.sync.checked)||"待核实")+" · "+(meta.sync.matched??"—")+" 人 · "+(meta.sync.teams??"—")+" 组";
}
function types(){return Array.from($("types").querySelectorAll("input:checked"),c=>c.value);}
function range(key){
  const end=new Date(meta.latest+"T00:00:00Z"),start=new Date(end);
  if(key==="month") start.setUTCDate(1);
  else if(key==="prev"){end.setUTCDate(0);start.setTime(+end);start.setUTCDate(1);}
  else start.setUTCDate(start.getUTCDate()-Number(key)+1);
  $("from").value=iso(start);$("to").value=iso(end);
  document.querySelectorAll("[data-range]").forEach(b=>b.classList.toggle("selected",b.dataset.range===key));
}
function reset(){
  for(const key of textKeys) if(!["group","dataType"].includes(key))$(key).value="";
  $("group").value="editor";$("dataType").value="0";
  for(const p of Object.values(picks)){p.selected.clear();p.refresh();}
  document.querySelectorAll("#types input").forEach(c=>c.checked=true);
  range("7");sort="spent";desc=true;advanced(false);
}
function filters(){
  const f={};
  for(const k of textKeys){const v=$(k).value.trim();if(v)f[k]=v;}
  for(const [k,p] of Object.entries(picks))if(p.selected.size)f[k]=Array.from(p.selected);
  return f;
}
function hasDetail(row){return types().some(t=>row.details[t]);}
function format(key,v){
  if(v==null)return key==="violations"?"不适用":key==="roas"?"—":"待核实";
  if(key==="spent"||key==="income")return money.format(v);
  return key==="roas"?(v*100).toFixed(2)+"%":count.format(v);
}
function sortRows(a,b){
  const x=a[sort],y=b[sort];
  if(x==null||y==null)return x==null&&y==null?0:x==null?1:-1;
  const cmp=typeof x==="number"?x-y:x<y?-1:x>y?1:0;
  return desc?-cmp:cmp;
}
function render(){
  if(!result)return;
  const f=result.filters,group=f.group||"editor",words=!!f.words,teamOnly=group==="team";
  const shown=f.compare==="1"?{...metrics,quality:"当期超千数"}:metrics;
  const captions={name:group==="initiator"?"发起人":"剪辑师",team:"运营组",word:"关键词"};
  const dims=[...(teamOnly?[]:["name"]),"team",...(words?["word"]:[]),"period"];
  const head=make("tr");
  for(const key of [...dims,...Object.keys(shown)]){
    const th=make("th",null,dims.includes(key)?"dimension":"");
    if(key==="period"){th.textContent="统计时间";head.append(th);continue;}
    th.setAttribute("aria-sort",key!==sort?"none":desc?"descending":"ascending");
    th.append(btn((shown[key]||captions[key])+(key===sort?(desc?" ↓":" ↑"):" ↕"),()=>{
      if(sort===key)desc=!desc;else{sort=key;desc=!dims.includes(key);}
      page=1;render();
    }));th.title=tooltips[key]||"点击排序";head.append(th);
  }
  $("thead").replaceChildren(head);
  const rows=[...result.rows].sort(sortRows),size=Number($("size").value);
  const pages=Math.max(1,Math.ceil(rows.length/size));page=Math.min(page,pages);
  const subset=rows.slice((page-1)*size,page*size),frag=document.createDocumentFragment();
  function add(r,part="",sum=false){
    const expanded=opened.has(r);
    const tr=make("tr",null,sum?"sum":part?"detail":expanded?"opened":"");
    dims.forEach((key,i)=>{
      const td=make("td",null,key==="period"?"period":"dimension");
      if(sum) td.textContent=i===0?"全表合计":"";
      else if(part)td.textContent=i===0?"↳ "+part:"";
      else if(key==="period"){
        td.append(make("span",f.from));if(f.from!==f.to)td.append(make("span",f.to));
      }else if(i===0){
        const b=btn(r[key],()=>{if(expanded)opened.delete(r);else opened.add(r);render();},"person");
        b.setAttribute("aria-expanded",String(expanded));if(!teamOnly)b.title="ID "+r.id;
        td.append(b);
      }else td.textContent=r[key];
      tr.append(td);
    });
    const values=part?r.details[part]:r;
    for(const k in shown){
      const v=values[k];const td=make("td",format(k,v),v==null?"na":k==="hot"&&v>0?"accent":"");
      tr.append(td);
    }
    frag.append(tr);
  }
  if(rows.length)add(result.total,"",true);
  for(const r of subset){add(r);if(opened.has(r))for(const t of types())add(r,t);}
  $("tbody").replaceChildren(frag);
  $("page").textContent=page+" / "+pages;
  $("prev").disabled=page===1;$("next").disabled=page===pages;
  $("rowsInfo").textContent=rows.length?"第 "+((page-1)*size+1)+"–"+Math.min(page*size,rows.length)+" 行，共 "+rows.length+" 行":"共 0 行";
  $("empty").hidden=!!rows.length;
  $("expand").disabled=!rows.length;
  $("expand").textContent=opened.size===rows.length&&rows.length?"全部收起":"全部展开";
  $("hint").textContent="点击"+(teamOnly?"运营组":captions.name)+"展开，勾选仅影响明细";
  $("summary").textContent=rows.length+" 行 · "+(result.elapsed/1000).toFixed(3)+" 秒"+(result.cached?" · 已缓存":"");
  $("asof").textContent="数据截至 "+result.latest+"　·　更新于 "+datecn(result.updated)+"　·　每小时更新";
  $("basis").textContent=(f.from<result.earliest||f.to>result.latest?"所选区间超出覆盖范围，投放数据仅覆盖 "+result.earliest+" 至 "+result.latest+"。 ":"")+"投放 "+f.from+" 至 "+f.to+"　·　制作 "+(f.madeFrom||f.from)+" 至 "+(f.madeTo||f.to)
    +"　·　累计消耗至 "+result.latest+"　·　跑量 > $1,000，爆款 > $10,000　·　FB 仅计能关联到素材的违规事件。";
}
async function query(){
  if(loading)return;
  const f=filters();closePicker();warning("");
  if(!f.from||!f.to||f.from>f.to||!!f.madeFrom!==!!f.madeTo||f.madeFrom>f.madeTo){warning("请检查统计时间及素材创建时间的起止日期。");return;}
  loading=true;$("search").disabled=true;$("search").textContent="查询中…";$("export").disabled=true;
  try{
    result=await request("query",{filters:f});opened.clear();page=1;
    if((sort==="quality"&&!f.compare)||(sort==="word"&&!result.filters.words)||(sort==="name"&&f.group==="team")){sort="spent";desc=true;}
    render();document.querySelector(".tableBox").scrollTop=0;
  }catch(e){warning(e.message+(result?"。下方保留上次查询结果。":""));}
  finally{loading=false;$("search").disabled=false;$("search").textContent="查询";$("export").disabled=!result;}
}
async function download(){
  if(!result||loading)return;
  const b=$("export");b.disabled=true;
  try{
    if(JSON.stringify(filters())!==JSON.stringify(lastFilters)){warning("筛选条件已修改，请查询后再导出。");return;}
    const {version,revision,filters:f}=result;
    const file=await request("export",{version,revision,filters:f,sort,desc,types:types()});
    const url=URL.createObjectURL(file),a=make("a");a.href=url;a.download="剪辑师与运营组统计_"+f.from+"_"+f.to+".xlsx";
    document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);
  }catch(e){warning(e.message);}finally{b.disabled=false;}
}
let lastFilters={};
async function search(){const before=result,requested=filters();await query();if(result!==before)lastFilters=requested;}
function advanced(open){$("advanced").hidden=!open;$("more").textContent=open?"收起筛选 ▴":"更多筛选 ▾";$("more").setAttribute("aria-expanded",String(open));}
function edit(r){
  replacing=r?.rev||0;$("effective").value=r?.effective||meta.latest;
  $("teamName").value=r?.team||"";$("editTitle").textContent=r?"修正归属记录":"新增归属";$("newEntry").hidden=!r;
}
async function timeline(){
  const id=++seq;edit(null);$("timeline").textContent="正在加载…";$("save").disabled=true;
  try{
    const data=await request("membership?uid="+encodeURIComponent($("person").value));
    if(id!==seq)return;
    revision=data.revision;$("timeline").replaceChildren();
    for(const r of data.records.slice().reverse()){
      const line=make("div",null,"change"+(r.replaced?" old":"")),title=make("div",(r.effective==="1970-01-01"?"历史起始":r.effective)+"　"+r.team);
      title.append(make("small",r.origin+" · "+datecn(r.changed)+(r.replaced?" · 已修正":"")));
      line.append(title);if(!r.replaced)line.append(btn("修正",()=>edit(r),"link"));
      $("timeline").append(line);
    }
    if(!data.records.length)$("timeline").textContent="暂无分组记录，当前归入未分组。";
    $("save").disabled=false;
  }catch(e){$("timeline").textContent=e.message;}
}
$("adjust").onsubmit=async e=>{
  e.preventDefault();$("save").disabled=true;
  try{
    await request("membership",{uid:$("person").value,effective:$("effective").value,team:$("teamName").value,revision,replaces:replacing});
    $("mappingStatus").textContent="已保存，历史归属已更新。";
    meta=await request("options");initOptions();await timeline();await search();
  }catch(err){$("mappingStatus").textContent=err.message;$("save").disabled=false;}
};
async function boot(first){
  try{
    auth=await request("/api/ui/topbar");
    UiTopbar.render({auth,userCard:"#userCard",authButton:"#authButton",refreshButton:"#refresh"});
    QuickNav.render({container:"#quickNav",auth,activeKey:"editorInsights"}).catch(()=>{});
    if(!auth.authenticated){hideReport("请先使用飞书登录。");return;}
    meta=await request("options");initOptions();$("access").hidden=true;$("workspace").hidden=false;
    if(first||!result) reset();
    $("from").min=meta.earliest;$("to").max=meta.latest;
    if(first) {
      const params=new URLSearchParams(location.search);
      const values=params.getAll("user_id[]").filter(id=>meta.editors.includes(id));
      for(const [param,id] of [["dt[start]","from"],["dt[end]","to"],["resource_created_at[start]","madeFrom"],["resource_created_at[end]","madeTo"]]){
        const d=params.get(param);
        if(d && /^\d{4}-\d{2}-\d{2}$/.test(d))$(id).value=d;
      }
      if(params.has("dt[start]"))document.querySelectorAll("[data-range]").forEach(b=>b.classList.remove("selected"));
      values.forEach(id=>picks.editors.selected.add(id));picks.editors.refresh();
    }
    await search();
  }catch(e){hideReport(e.message);}
}
function drawer(open){$("sidebar").classList.toggle("open",open);$("mask").hidden=!open;$("menu").setAttribute("aria-expanded",String(open));}
$("menu").onclick=()=>drawer(true);$("mask").onclick=()=>drawer(false);
$("authButton").onclick=()=>UiTopbar.handleAuthAction({auth});$("refresh").onclick=()=>boot(false);
document.addEventListener("pointerdown",e=>{if(active&&!active.menu.parentElement.contains(e.target))closePicker();});
document.addEventListener("keydown",e=>{if(e.key==="Escape"){closePicker();drawer(false);}});
$("filters").onsubmit=e=>{e.preventDefault();search();};
$("reset").onclick=()=>{reset();search();};
$("clearDates").onclick=()=>{$("madeFrom").value="";$("madeTo").value="";};
$("more").onclick=()=>advanced($("advanced").hidden);
$("export").onclick=download;
$("expand").onclick=()=>{if(opened.size===result.rows.length)opened.clear();else result.rows.filter(hasDetail).forEach(r=>opened.add(r));render();};
$("prev").onclick=()=>{page--;render();document.querySelector(".tableBox").scrollTop=0;};
$("next").onclick=()=>{page++;render();document.querySelector(".tableBox").scrollTop=0;};
$("size").onchange=()=>{page=1;render();};
$("shortcuts").onclick=e=>{if(e.target.dataset.range)range(e.target.dataset.range);};
for(const id of ["from","to"])$(id).onchange=()=>document.querySelectorAll("[data-range]").forEach(b=>b.classList.remove("selected"));
$("explain").onclick=()=>$("help").showModal();
$("manage").onclick=()=>{$("mappingStatus").textContent="";$("mapping").showModal();timeline();};
$("person").onchange=()=>{$("mappingStatus").textContent="";timeline();};
$("newEntry").onclick=()=>edit(null);
document.querySelectorAll("[data-close]").forEach(b=>b.onclick=()=>b.closest("dialog").close());
boot(true);
})();
