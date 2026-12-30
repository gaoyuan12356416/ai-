"use strict";
const $ = id => document.getElementById(id);
const data = JSON.parse($("snapshot").textContent);
const {days,titles,fields} = data;
const last = days.length-1;
const siteMap = {"2116":"X","2250":"TikTok","2284":"YouTube","2310":"Facebook"};
const deviceMap = {ios:"iOS",android:"Android"};
const labels = {A:"App",B:"H5"}, rate={A:0.55,B:0.8};
const unit = {net:"分成",gross:"毛收入",iap:"充值",iaa:"广告"};
const langs = {en:"英语",es:"西语",pt:"葡语",fr:"法语",de:"德语",th:"泰语",tr:"土耳其语",ko:"韩语",ja:"日语",id:"印尼语",vi:"越南语",it:"意大利语",zh:"中文",ru:"俄语",ar:"阿语",hi:"印地语"};
const esc = str => String(str).replace(/[<>&"']/g,c=>({"<":"&lt;",">":"&gt;","&":"&amp;",'"':"&quot;","'":"&#39;"}[c]));
const num = (v,n=0) => v==null || !Number.isFinite(v) ? "—" : v.toLocaleString("en-US",{minimumFractionDigits:n,maximumFractionDigits:n});
const usd = v => v==null?"—":"$"+num(v,2);
const signed = v => v==null?"—":(v<0?"−":v>0?"+":"")+usd(Math.abs(v));
const pct = v => v==null?"—":num(v*100,2)+"%";
const ratio = (a,b) => b && a!=null ? a/b : null;
const badge = arm => `<span class="badge ${arm}">${arm} · ${labels[arm]}</span>`;
const tone = v => v>0?"pos":v<0?"neg":"";
const fullName = a => a+" · "+labels[a];
const option = (key,label,yes=false)=>`<option value="${esc(key)}"${yes?" selected":""}>${esc(label)}</option>`;
const dateTime = (time,offset=0) => new Date((time+offset*3600)*1000).toISOString().slice(0,16).replace("T"," ");
const siteName = s => siteMap[s] || s;
const langName = s => s==="?"?"未匹配":(langs[s]||s)+" · "+s;
const entries = data.rows.map(([d,a,c,s,m,t,...vals]) => ({
  d,a,c,site:s,device:m,drama:t,lang:titles[t]?.[1]||"?",vals,
  search:((titles[t]?.[0]||"")+" "+t).toLowerCase()
}));
const names = [...new Set(entries.map(r=>r.drama))].filter(Boolean);
function options(id,empty,format) {
  $(id).innerHTML=option("",empty)+[...new Set(entries.map(r=>r[id]))].sort().map(key=>option(key,format(key))).join("");
}
options("site","全部平台",siteName);
options("device","全部设备",s=>deviceMap[s]||s);
options("lang","全部语言",langName);
$("names").innerHTML=names.map(t=>option(t,titles[t]?.[0]||t)).join("");
$("asof").innerHTML=days.map((day,i)=>option(i,day,i===last)).reverse().join("");
const empty = () => Object.fromEntries(fields.map(k=>[k,0]));
function add(row,vals) {
  for(let j=0;j<vals.length;j++)row[fields[j]]+=vals[j];
}
function merge(rows){
  const total=empty();
  for(const row of rows)for(const k of fields)total[k]+=row[k];
  return total;
}
let measure="net",tab="daily",dim="site",metric="income",sort="money",desc=true,page=0,age="all";
let asof,arms,subset,filtered,totals,perDay,cohorts,cumulative,downloads,scope;
function dollars(a,i,x,type=measure){
  if(type==="net")return (i+x)*(a==="A"?55:80)/1e6;
  return (type==="iap"?i:type==="iaa"?x:i+x)/1e4;
}
const money=(a,r,type=measure)=>dollars(a,r.i,r.a,type);
const fresh=(a,r)=>dollars(a,r.fi,r.fa);
const returning=(a,r)=>dollars(a,r.i-r.fi,r.a-r.fa);
const rpm=(a,r)=>ratio(1000*money(a,r),r.visits);
const both=(fn)=>arms.reduce((sum,a)=>sum+fn(a),0);
function calculate(){
  asof=+$("asof").value;
  arms=$("arm").value?[$("arm").value]:["A","B"];
  const keys=["site","device","lang"];
  const q=$("drama").value.trim().toLowerCase();
  filtered=!!q||keys.some(k=>$(k).value);
  subset=entries.filter(r=>r.d<=asof && arms.includes(r.a) && keys.every(k=>!$(k).value||r[k]===$(k).value) && (!q||r.search.includes(q)));
  scope=[...keys.filter(k=>$(k).value).map(k=>$(k).selectedOptions[0].textContent),q,arms.length===1?fullName(arms[0]):""].filter(Boolean).join(" / ")||"全部";
  perDay={};cohorts={};totals={};cumulative={};
  for(const a of arms){
    perDay[a]=days.map(empty);
    cohorts[a]=days.map(()=>Array.from({length:7},empty));
  }
  for(const r of subset){
    add(perDay[r.a][r.d],r.vals);
    add(cohorts[r.a][r.c][r.d-r.c],r.vals);
  }
  for(const a of arms){
    cumulative[a]=perDay[a].map((row,i)=>merge(perDay[a].slice(0,i+1)));
    totals[a]=cumulative[a][asof];
  }
}
const title=()=>unit[measure];
function metrics(){
  $("prev").disabled=asof===0;
  $("next").disabled=asof===last;
  const cards=[
    ["当日纯新增","新客首日",a=>fresh(a,perDay[a][asof])],
    ["此前新增当日贡献","跨日",a=>returning(a,perDay[a][asof])],
    ["当日总"+title(),days[asof].slice(5),a=>money(a,perDay[a][asof])],
    ["截至当日累计"+title(),"实验起至今",a=>money(a,totals[a])]
  ];
  $("metrics").innerHTML=cards.map(([name,tag,fn],i)=>`<article class="metric"><div class="label">${name}<span class="tag">${i===3?days[0].slice(5)+" 至 "+days[asof].slice(5):tag}</span></div>
    <div class="big">${usd(both(fn))}</div>${arms.map(a=>`<div class="item ${a}">${badge(a)}<small>${i<2&&a==="B"?"估算":measure==="net"?num(rate[a]*100)+"%":""}</small><b>${usd(fn(a))}</b></div>`).join("")}</article>`).join("");
  $("caption").innerHTML=`${days[asof]} UTC · ${title()}（美元） · ${arms.length===2?"大字为两组合计。":""}当日总额 = 当日纯新增 + 此前新增当日贡献。App 按安装日，H5 按实验标识首次出现新增信号日估算，无法逐人排除回流。<a href="#method">查看口径</a>`;
  const notes=[];
  if(!subset.length)notes.push("所选条件下没有入组样本，请调整筛选。");
  if(late)notes.push("上次更新后有统计日或复算时段尚未同步，以下保留最近一次可核对的结果。");
  if(filtered)notes.push(`正在查看 ${esc(scope)}。曝光只按日期和组别记录，细分后不展示曝光或原日报回填。`);
  $("notice").innerHTML=notes.length?`<div class="alert">${notes.join(" ")}</div>`:"";
  if(!subset.length)$("metrics").innerHTML="";
}
function compare(){
  const a=totals.A,b=totals.B;
  let msg=`<strong>累计表现</strong>　截至 ${days[asof]} UTC`;
  if(a&&b&&a.visits&&b.visits&&(a.p||b.p)&&a.new&&b.new){
    const gap=money("B",b)-money("A",a)*b.visits/a.visits;
    const lift=ratio(rpm("B",b),rpm("A",a));
    msg=`按 H5 组 ${num(b.visits)} 个入组浏览器折算，H5 比 App ${gap>0?"多":gap<0?"少":"相同"} <strong class="${tone(gap)}">${gap===0?"":usd(Math.abs(gap))}</strong> ${title()}`;
    if(lift!=null)msg+=`　每千入组相对变化 <b class="${tone(lift-1)}">${lift>1?"+":""}${pct(lift-1)}</b>`;
  } else if(arms.length===2)msg+="　·　样本或购买回传不足，暂不折算差额";
  const cols=["分组","入组浏览器","新增数","新增 / 入组","购买次数","付费人数","累计充值","累计广告","累计毛收入","累计分成","千入组"+title()];
  $("compare").innerHTML=`<div class="insight"><div>${msg}</div><span class="sub">累计口径 · 仅作观察，未满 7 天的批次仍会变化</span></div>`+
    grid(cols,arms.map(k=>{
      const r=totals[k];
      return [badge(k)+"　"+num(rate[k]*100)+"%",num(r.visits),num(r.new),pct(ratio(r.new,r.visits)),num(r.p),k==="A"?num(r.firstPaid):"不可去重",
        usd(r.i/1e4),usd(r.a/1e4),usd(money(k,r,"gross")),usd(money(k,r,"net")),usd(rpm(k,r))];
    }),[10]);
}
function grid(cols,rows,bold=[]){
  if(!rows.length)return '<div class="blank">当前范围暂无可展示数据</div>';
  return `<div class="scroll"><table><thead><tr>${cols.map(c=>`<th>${c}</th>`).join("")}</tr></thead><tbody>`+
    rows.map(row=>`<tr>${row.map((v,j)=>`<td class="${v==="—"?"dim":bold.includes(j)?"bold":""}">${v}</td>`).join("")}</tr>`).join("")+
    "</tbody></table></div>";
}
function block(name,desc,buttons,body){
  return `<section class="panel block"><div class="sectiontop"><div><h2>${name}</h2><p>${desc}</p></div><div class="switch">${buttons}</div></div>${body}</section>`;
}
const downloadBtn=(id="current")=>`<button data-download="${id}">导出 CSV</button>`;
const selectBox=(key,options,value)=>`<select id="${key}" aria-label="${({mode:"明细指标",dim:"细分维度",age:"观察天数"})[key]}">${Object.entries(options).map(([k,label])=>option(k,label,k===value)).join("")}</select>`;
const historyDays=()=>Array.from({length:asof+1},(_,i)=>i);
const hit=(a,d)=>filtered?null:data.hits[d][a==="A"?0:1];
const yday=(a,d)=>d===0?null:money(a,perDay[a][d])-money(a,perDay[a][d-1]);
function series(a,d) {
  const row=perDay[a][d],sum=cumulative[a][d];
  return {
    pure:fresh(a,row),old:returning(a,row),total:money(a,row),life:money(a,sum),
    day0:money(a,cohorts[a][d][0]),first:money(a,merge(cohorts[a][d])),
    prev:yday(a,d),pureLife:fresh(a,sum),sumOld:returning(a,sum)
  };
}
function daily(){
  const mode=selectBox("mode",{income:"新增与累计",funnel:"流量与转化",money:"充值与广告",eff:"变现效率"},metric);
  const headers={
    income:["统计日 UTC","分组","纯新增"+title(),"此前新增贡献","当日合计","截至日累计","较前日增减","累计纯新增","当日入组 D0","本批次截至所选日"],
    funnel:["统计日 UTC","分组","曝光","首次入组","累计入组","新增","累计新增","购买次数","新客购买次数¹","付费人数","首次付费人数","累计付费人数","累计购买次数","累计千入组"+title()],
    eff:["截至 UTC","分组","千入组分成","千曝光分成","千入组购买次数","订单均价","人均充值¹","人均毛收入²","付费率¹","广告占比","纯新增占比","首日毛收入 / 新增"],
    money:["统计日 UTC","分组","当日充值","当日广告","当日毛收入","当日分成","纯新增充值","纯新增广告","累计充值","累计广告","累计毛收入","累计分成","退款单列"]
  };
  const rows=[];
  for(const d of historyDays().reverse())for(const a of arms){
    const t=perDay[a][d],c=cumulative[a][d],s=series(a,d);
    const exposure=filtered?null:data.hits.slice(0,d+1).reduce((s,h)=>s+h[a==="A"?0:1],0);
    const vals={
      eff:[usd(ratio(1000*money(a,c,"net"),c.visits)),usd(ratio(1000*money(a,c,"net"),exposure)),num(ratio(1000*c.p,c.visits),2),usd(ratio(c.i/1e4,c.p)),a==="A"?usd(ratio(c.i/1e4,c.firstPaid)):"—",usd(ratio(money(a,c,"gross"),c.new)),a==="A"?pct(ratio(c.firstPaid,c.new)):"—",pct(ratio(c.a,c.i+c.a)),pct(ratio(c.fi+c.fa,c.i+c.a)),usd(ratio((c.fi+c.fa)/1e4,c.new))],
      income:[usd(s.pure),usd(s.old),usd(s.total),usd(s.life),signed(s.prev),usd(s.pureLife),usd(s.day0),usd(s.first)],
      funnel:[num(hit(a,d)),num(t.visits),num(c.visits),num(t.new),num(c.new),num(t.p),num(t.fp),...((a==="A")?[num(t.paid),num(t.firstPaid),num(c.firstPaid)]:["—","—","—"]),num(c.p),usd(rpm(a,c))],
      money:[usd(t.i/1e4),usd(t.a/1e4),usd(money(a,t,"gross")),usd(money(a,t,"net")),usd(t.fi/1e4),usd(t.fa/1e4),usd(c.i/1e4),usd(c.a/1e4),usd(money(a,c,"gross")),usd(money(a,c,"net")),a==="A"?usd(t.refund/1e4):"—"]
    };
    rows.push([`<button class="link" data-day="${d}">${days[d]}</button>`,badge(a),...vals[metric]]);
  }
  const note={eff:"均按截至该日累计计算。¹ 按 App 去重付费人数计算。² 毛收入 ÷ 新增数，H5 使用表内新增合计。纯新增占比按毛收入计算。",income:"同一行的前两项相加为当日合计。累计从开测日算起，点击日期查看当天。",funnel:"¹ 按当日新安装或 H5 首次新增信号估算。H5 只有新增合计和购买事件，不能去重付费人数。",money:"均为美元。充值、广告为分成前金额，App 退款按回传符号单列。"};
  return block("每日收入与转化",note[metric],mode+downloadBtn("daily"),grid(headers[metric],rows,metric==="income"?[4,5]:metric==="funnel"?[4,6]:metric==="eff"?[2,5]:[5,11]))+
    `<div class="charts">${chart("当日纯新增"+title(),(a,d)=>series(a,d).pure)}${chart("截至每日累计"+title(),(a,d)=>series(a,d).life)}</div>`;
}
function chart(name,fn) {
  const max=Math.max(.00001,...historyDays().flatMap(d=>arms.map(a=>Math.abs(fn(a,d)))));
  return `<section class="panel chart"><div class="subhead"><h3>${name}</h3><div class="legend">${arms.map(badge).join("")}</div></div>`+
    historyDays().map(d=>`<div class="barline"><span>${days[d].slice(5)}</span><div>`+arms.map(a=>`<div class="bargrid ${a}"><div class="barbg"><div class="bar" style="width:${Math.abs(fn(a,d))*100/max}%"></div></div><strong>${usd(fn(a,d))}</strong></div>`).join("")+"</div></div>").join("")+"</section>";
}
function cohort(){
  const span=Array.from({length:7},(_,i)=>i);
  const cols=["首次入组 UTC","分组","入组浏览器","观察进度",...span.map(d=>"D"+d),"合计"+title(),"千入组"+title(),"新增","购买次数","付费人数"];
  const matrix=[],rows=[];
  for(const day of historyDays().reverse()){
    if(age!=="all" && asof-day<Number(age))continue;
    for(const a of arms){
      const c=cohorts[a][day],stop=age==="all"?Math.min(asof-day,6):Number(age);
      const x=merge(c.slice(0,stop+1));
      if(!x.visits)continue;
      const m=span.map(d=>d<=stop?money(a,c[d]):null);
      const count=a==="A"?x.firstPaid:null;
      const end=[money(a,x),rpm(a,x),x.new,x.p,count];
      const progress=stop===6?"已满 7 日":`截至 D${stop}`;
      rows.push([days[day],badge(a),num(x.visits),progress,...m.map(usd),usd(end[0]),usd(end[1]),num(x.new),num(x.p),num(count)]);
      matrix.push([days[day],fullName(a),x.visits,progress,...m,...end]);
    }
  }
  downloads.current=["入组批次",cols,matrix];
  const choices={all:"实际已观察天数"};
  for(const d of span)choices[d]=d===0?"仅看 D0":`统一看 D0 至 D${d}`;
  return block("入组批次 · "+title(),"D0 为浏览器首次入组的 UTC 日，各格为当日贡献。未观察或超出筛选范围显示 —。选择相同天数可比较同龄批次。",
    selectBox("age",choices,age)+downloadBtn(),grid(cols,rows,[11,12]));
}
const dims={site:"平台",device:"设备",lang:"剧目语言",drama:"剧目",cross:"平台 × 设备"};
function dimText(r){
  const t=r.drama;
  return {site:siteName(r.site),device:deviceMap[r.device]||r.device,lang:langName(r.lang),
    drama:t?titles[t]?.[0]||t:"未匹配剧目",cross:siteName(r.site)+" · "+(deviceMap[r.device]||r.device)}[dim];
}
function breakdown(){
  const grouped=new Map();
  for(const r of subset){
    const code=dim==="cross"?r.site+"/"+r.device:r[dim];
    const key=code+"|"+r.a;
    if(!grouped.has(key))grouped.set(key,{a:r.a,code,label:dimText(r),sum:empty(),now:empty()});
    const v=grouped.get(key);
    add(v.sum,r.vals);
    if(r.d===asof)add(v.now,r.vals);
  }
  const columns={label:dims[dim],a:"分组",visits:"累计入组",new:"累计新增",orders:"累计购买",fresh:"当日纯新增",today:"当日合计",money:"累计"+title(),share:"组内收入占比",rpm:"千入组"+title(),rate:"新增 / 入组",payers:"累计付费人数",iap:"累计充值",iaa:"累计广告"};
  const ranks=[...grouped.values()].map(({code,label,a,sum,now})=>({code,label,a,visits:sum.visits,new:sum.new,orders:sum.p,
    fresh:fresh(a,now),today:money(a,now),money:money(a,sum),share:ratio(money(a,sum),money(a,totals[a])),
    rpm:rpm(a,sum),rate:ratio(sum.new,sum.visits),payers:a==="A"?sum.firstPaid:null,iap:sum.i/1e4,iaa:sum.a/1e4}));
  ranks.sort((a,b)=>{
    if(a[sort]==null || b[sort]==null)return Number(a[sort]==null)-Number(b[sort]==null);
    const diff=typeof a[sort]==="string"?a[sort].localeCompare(b[sort]):a[sort]-b[sort];
    return (desc?-1:1)*diff||b.visits-a.visits||a.a.localeCompare(b.a);
  });
  const cols=Object.entries(columns).map(([k,s])=>`<button data-sort="${k}">${s}${sort===k?(desc?" ↓":" ↑"):""}</button>`);
  const limit=20;
  const rows=ranks.slice(page*limit,(page+1)*limit).map(x=>{
    const label=`<span class="dramaName" title="${esc(x.label)}">${esc(x.label)}</span>`+
      (dim==="drama"&&x.code?`<code>${esc(x.code)}</code>`:"");
    return [x.code?`<button class="link" data-pick="${esc(x.code)}">${label}</button>`:label,badge(x.a),num(x.visits),num(x.new),num(x.orders),usd(x.fresh),usd(x.today),usd(x.money),pct(x.share),usd(x.rpm),pct(x.rate),num(x.payers),usd(x.iap),usd(x.iaa)];
  });
  downloads.current=[dims[dim],["细分代码",...Object.values(columns)],ranks.map(r=>[r.code,...Object.keys(columns).map(k=>r[k])])];
  const pager=ranks.length>limit?`<div class="paginator"><span>共 ${num(ranks.length)} 行 · 第 ${page+1} / ${Math.ceil(ranks.length/limit)} 页</span><div class="switch"><button data-move="-1" ${page===0?"disabled":""}>上一页</button><button data-move="1" ${(page+1)*limit>=ranks.length?"disabled":""}>下一页</button></div></div>`:"";
  return block("按"+dims[dim]+"拆分 · "+title(),"按浏览器首次入组归属。点击表头排序，点击名称筛选。导出包含全部页。",selectBox("dim",dims,dim)+downloadBtn(),grid(cols,rows,[7,9])+pager);
}
function audit(){
  if(filtered)return block("回填对账","早报只保存分组汇总。","",'<div class="blank">清除细分条件后可核对早报原值。 <button data-clear="yes">清除细分</button></div>');
  const cols=["统计日 UTC","分组","当日早报原值","当日最新","本日回填","早报累计","复算累计","累计修正","修正中属往日","较上份早报净增"];
  const rows=[],matrix=[];
  const original=(d,a,i)=>{const x=data.archive[days[d]]?.[a]?.[i];return x?dollars(a,...x):null;};
  for(const d of historyDays().reverse())for(const a of arms){
    const before=original(d,a,0),old=original(d,a,1),prior=original(d-1,a,1);
    const {total,life}=series(a,d);
    const delta=before==null?null:total-before;
    const revised=old==null?null:life-old;
    const prev=revised==null||delta==null?null:revised-delta;
    const growth=d===0?null:prior==null?null:life-prior;
    const values=[before,total,delta,old,life,revised,prev,growth].map(n=>n!=null&&Math.abs(n)<1e-8?0:n);
    matrix.push([days[d],fullName(a),...values]);
    rows.push([days[d],badge(a),...values.map((v,j)=>[2,5,6,7].includes(j)?`<span class="${tone(v)}">${signed(v)}</span>`:usd(v))]);
  }
  downloads.current=["回填对账",cols,matrix];
  return block("早报原值与最新复算 · "+title(),"对比每个统计日的首次日报快照和最新账单。较上份早报净增 = 复算累计 − 前一统计日早报累计，含历史回填。",downloadBtn(),grid(cols,rows,[4,7]));
}
function dailyExport(){
  const cols=["统计日 UTC","分组","分成率","当日曝光","首次入组","当日新增","当日购买次数","纯新增购买次数","日付费人数","首次付费人数","纯新增充值","纯新增广告","纯新增毛收入","纯新增分成","此前新增贡献毛收入","此前新增贡献分成","当日充值","当日广告","当日毛收入","当日分成","单列退款","当日入组D0分成","当日入组至所选日分成","累计入组","累计新增","累计购买次数","累计付费人数","累计充值","累计广告","累计毛收入","累计分成","累计新客首日分成","累计千入组分成","当日分成较前日","累计曝光","累计千曝光分成","累计千入组购买次数","累计订单均价","累计人均充值（仅App付费用户）","累计毛收入/新增","累计付费率（仅App）","累计广告占比","累计纯新增毛收入占比","累计首日毛收入/新增","口径"];
  const rows=[];
  for(const d of historyDays())for(const a of arms){
    const t=perDay[a][d],c=cumulative[a][d],co=cohorts[a][d];
    const ne=dollars(a,t.fi,t.fa,"net");
    const exposure=filtered?null:data.hits.slice(0,d+1).reduce((s,h)=>s+h[a==="A"?0:1],0);
    rows.push([days[d],fullName(a),rate[a],hit(a,d),t.visits,t.new,t.p,t.fp,a==="A"?t.paid:null,a==="A"?t.firstPaid:null,
      t.fi/1e4,t.fa/1e4,(t.fi+t.fa)/1e4,ne,(t.i+t.a-t.fi-t.fa)/1e4,money(a,t,"net")-ne,t.i/1e4,t.a/1e4,money(a,t,"gross"),money(a,t,"net"),a==="A"?t.refund/1e4:null,
      money(a,co[0],"net"),money(a,merge(co),"net"),c.visits,c.new,c.p,a==="A"?c.firstPaid:null,c.i/1e4,c.a/1e4,money(a,c,"gross"),money(a,c,"net"),dollars(a,c.fi,c.fa,"net"),ratio(1000*money(a,c,"net"),c.visits),
      d?money(a,t,"net")-money(a,perDay[a][d-1],"net"):null,exposure,ratio(1000*money(a,c,"net"),exposure),ratio(1000*c.p,c.visits),ratio(c.i/1e4,c.p),a==="A"?ratio(c.i/1e4,c.firstPaid):null,ratio(money(a,c,"gross"),c.new),a==="A"?ratio(c.firstPaid,c.new):null,ratio(c.a,c.i+c.a),ratio(c.fi+c.fa,c.i+c.a),ratio((c.fi+c.fa)/1e4,c.new),a==="A"?"按新安装日":"按标识首次新增信号估算，无法按人去重"]);
  }
  return ["每日明细",cols,rows];
}
function download(key){
  const [name,head,rows]=downloads[key];
  function csv(v){
    if(v==null)return "";
    if(typeof v==="number")return String(+v.toFixed(6));
    let s=String(v);
    if(/^[\s]*[=+\-@]/.test(s))s="'"+s;
    return '"'+s.replace(/"/g,'""')+'"';
  }
  const matrix=[["筛选条件","数据截至 UTC","金额字段 USD","复算时间 北京",...head],
    ...rows.map(row=>[scope,days[asof],key==="daily"?"全部":title(),dateTime(data.refreshed,8),...row])];
  const blob=new Blob(["\ufeff"+matrix.map(row=>row.map(csv).join(",")).join("\r\n")],{type:"text/csv;charset=utf-8"});
  const a=document.createElement("a");
  a.href=URL.createObjectURL(blob);a.download=`DramaWave_${name}_${days[asof]}.csv`;
  document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(a.href),10000);
}
const end=Math.min(data.end,data.stopped||Infinity);
const finalDay=Math.floor((end-1)/86400)+6;
const done=Math.floor(data.start/86400)+last>=finalDay;
const now=Date.now()/1000;
const planned=[10*60+40,13*60+10,20*60+10];
const bjMinute=Math.floor((now+28800)%86400/60);
const late=!done && (now-data.refreshed>24*3600||planned.some(t=>bjMinute>=t && now-data.refreshed>(bjMinute-t+45)*60));
$("updated").textContent=`北京时间 ${dateTime(data.refreshed,8)} 更新`;
$("updated").classList.toggle("late",late);
$("window").textContent=`${days[0]} 至 ${data.asof} UTC　·　App / H5 各 5%　·　${done?"观察结束":now>=end?"已停止入组，跟踪中":"入组中"}`;
const excluded=data.exclusions;
const pending=excluded.h5_unknown||0;
$("definitions").innerHTML=[
  ["当日纯新增收入","App 只取实验入组后验证的新安装，按安装所在 UTC 日产生的充值与广告统计。H5 取实验专用标识首次出现新增用户信号当天的收入，多个用户可能共用同一标识，无法逐人识别回流、首购或复购。"],
  ["当日合计与累计","当日合计包含当天纯新增和此前新增用户在当天产生的收入。累计从实验开始算到所选日。历史按最新快照覆盖，更正计回原统计日，不再叠加到回传日。各项在汇总后独立四舍五入。"],
  ["毛收入与分成","毛收入 = 充值 + 广告。App 分成 55%，H5 分成 80%。退款单列，不冲减此处展示的分成。金额以美元计，首屏合计只含本实验两组。H5 按 revenues 表每日 D0 字段复算，不再叠加 D7。"],
  ["比较方法","每千入组收入 = 累计收入 ÷ 累计入组浏览器 × 1,000。等量差额 = H5 收入 − App 收入 × H5 入组量 ÷ App 入组量。不同批次观察时长不同，可在入组批次中统一天数。小样本的差额容易波动。"],
  ["归属与曝光","入组按浏览器去重。平台、设备和剧目按首次入组固定，后续跨剧点击也计在首次入口。剧目语言来自内容资料，不能当作访问国家。曝光是生成跳转页的次数。新增 / 入组按累计计算，H5 新增数为表内合计。"],
  ["入组窗口",`实际或计划入组区间为 ${dateTime(data.start)} 至 ${dateTime(end)} UTC，结束时刻不含在内。首次入组日为 D0，最晚观察至 D6。D0 可能不足 24 小时，和安装日或首次新增信号日可能不同。`],
  ["更新与延迟","按 UTC 已结束的统计日展示。北京时间 10:10 生成早报快照，12:40、19:40 再核对回填。已回传不代表最终结算。展示 — 表示无依据、未观察、分母为零或该维度不可用。"],
  ["最新全量核对 · "+data.asof,`App 过滤旧安装或再营销 ${num(data.filtered)} 个浏览器，待核事件 ${num((excluded.unknown||0)+(excluded.unverified||0))} 条。早于安装的广告 ${usd((excluded.ad_time||0)/1e4)}、H5 缺少新增信号的收入 ${usd(pending/1e4)} 未纳入。该项为全量快照，不随筛选变化。`]
].map(([h,b])=>`<div><h3>${esc(h)}</h3><p>${esc(b)}</p></div>`).join("");
function renderTab(){
  document.querySelectorAll("#tabs button").forEach(b=>b.classList.toggle("on",b.value===tab));
  $("report").innerHTML=subset.length?({daily,cohort,breakdown,audit})[tab]():'<div class="blank">当前范围暂无数据</div>';
}
function render(){
  page=0;
  calculate();
  metrics();
  $("download").disabled=!subset.length;
  $("compare").hidden=!subset.length;
  compare();
  downloads={daily:dailyExport()};
  renderTab();
}
function clearFilters(){
  for(const k of ["site","device","lang","drama"])$(k).value="";
}
function go(d){$("asof").value=String(d);render();}
$("prev").onclick=()=>go(asof-1);
$("next").onclick=()=>go(asof+1);
$("download").onclick=()=>download("daily");
$("reset").onclick=()=>{clearFilters();$("arm").value="";go(last);};
for(const key of ["asof","site","device","lang","arm"])$(key).onchange=render;
$("drama").oninput=render;
$("measure").onclick=e=>{
  if(e.target.tagName!=="BUTTON")return;
  measure=e.target.value;
  document.querySelectorAll("#measure button").forEach(b=>b.classList.toggle("selected",b.value===measure));
  render();
};
$("tabs").onclick=e=>{
  if(e.target.tagName!=="BUTTON")return;
  tab=e.target.value;page=0;renderTab();
};
$("report").onchange=e=>{
  if(e.target.id==="mode")metric=e.target.value;
  if(e.target.id==="age")age=e.target.value;
  if(e.target.id==="dim"){dim=e.target.value;sort="money";desc=true;page=0;}
  renderTab();
};
$("report").onclick=e=>{
  const x=e.target.closest("button")?.dataset;
  if(!x)return;
  if(x.download)return download(x.download);
  if(x.day!==undefined){go(+x.day);window.scrollTo({top:0,behavior:"smooth"});return;}
  if(x.sort){desc=sort===x.sort?!desc:!["a","label"].includes(x.sort);sort=x.sort;page=0;renderTab();}
  if(x.move){page+=Number(x.move);renderTab();}
  if(x.clear){clearFilters();render();}
  if(x.pick){
    if(dim==="cross")[$("site").value,$("device").value]=x.pick.split("/");
    else $(dim).value=x.pick;
    render();window.scrollTo({top:0,behavior:"smooth"});
  }
};
document.addEventListener("click",e=>{if(e.target.matches('a[href="#method"]'))$("method").open=true;});
render();
