(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const node = (tag, cls, text) => {
    const e=document.createElement(tag);
    if (cls) e.className=cls;
    if (text!=null) e.textContent=text;
    return e;
  };
  const btn=(label,click,cls="")=>{
    const b=node("button",cls,label);
    b.type="button";
    b.onclick=click;
    return b;
  };
  const fmt = n => String(n).padStart(2,"0");
  const size = n => n>=1073741824?(n/1073741824).toFixed(2)+" GB":n>=1048576?
    (n/1048576).toFixed(1)+" MB":Math.round(n/1024)+" KB";
  const lang = v=>({en:"英语",es:"西班牙语",ko:"韩语",zh:"中文",ja:"日语",fr:"法语",de:"德语",pt:"葡萄牙语",id:"印尼语",th:"泰语",ar:"阿拉伯语",vi:"越南语"})[v]||v||"未知语种";
  const selected=new Map(), marks=new Set(), pending=new Map();
  let auth={}, items=[], visible=[], active=null, ep=null, ids=[], previewKey=0;
  let queueMode="", toastTimer, sourceTimer, loading=false;
  const video=$("video"), drawer=$("drawer");
  function notify(text) {
    clearTimeout(toastTimer);
    $("toast").textContent=text;
    $("toast").hidden=false;
    toastTimer=setTimeout(()=>{$("toast").hidden=true;},4200);
  }
  async function api(route,signal) {
    const res=await fetch(route,{credentials:"same-origin",cache:"no-store",signal});
    const json=await res.json().catch(()=>null);
    if (!res.ok || !json) throw Object.assign(new Error(json?.message || (res.status===401?"请重新登录":"读取失败，请稍后重试")),{status:res.status});
    return json;
  }
  const queue = new window.VividQueue(source, queueChange);
  const destination = window.VividQueue.destination;
  const namingRule = "剧名_剧ID_EP001.mp4";
  function source(episode) {
    return new Promise((resolve,reject)=>{
      if (!pending.has(episode.id)) pending.set(episode.id,[]);
      pending.get(episode.id).push({episode,resolve,reject});
      if (!sourceTimer) sourceTimer=setTimeout(flushSources,15);
    });
  }
  async function readSources(ids,signal,exporting=false) {
    const data=await api("/api/vividdrama/"+(exporting?"export":"sources")+"?ids="+ids.join(","),signal);
    return new Map(data.items.map(r=>[r.id,r]));
  }
  function matchesEpisode(r,episode) {
    return r?.url && r.version===episode.version && r.filename===episode.filename &&
      r.number===episode.number && r.cid===episode.cid && r.app_id===episode.app_id;
  }
  async function flushSources() {
    const work=new Map(pending);
    pending.clear();sourceTimer=null;
    try {
      const index=await readSources([...work.keys()]);
      for (const [id,requests] of work) {
        const r=index.get(id);
        for (const {episode,resolve,reject} of requests) {
          if (!matchesEpisode(r,episode)) {
            reject(new Error("资源已变更或不可用，请刷新剧库重新选集"));
          } else resolve(r);
        }
      }
    } catch (error) {
      for (const requests of work.values()) for (const q of requests) q.reject(error);
    }
  }

  function setNotice(text,retry=false) {
    $("notice").hidden=!text;
    $("noticeText").textContent=text;
    $("retryLoad").hidden=!retry;
  }
  async function boot(refresh=false) {
    if (loading) return;
    loading=true;
    $("reload").disabled=true;
    try {
      auth=await api("/api/ui/topbar");
      UiTopbar.render({auth,userCard:$("userCard"),authButton:$("authBtn"),logoutText:"退出登录"});
      QuickNav.render({container:$("quickNav"),activeKey:"vividDramaLibrary",auth}).catch(()=>{});
      if (!auth.authenticated) {
        $("workspace").hidden=true;
        setNotice("请使用飞书登录后进入掌阅短剧库。");
        return;
      }
      const data=await api("/api/vividdrama/catalog"+(refresh?"?refresh=1":""));
      items=data.items;
      const live=new Map(), variantCounts=new Map();
      for (const d of items) variantCounts.set(d.cid,(variantCounts.get(d.cid)||0)+1);
      for (const d of items) {
        d.hasVariants=variantCounts.get(d.cid)>1;
        d.search=[d.cid,d.series,d.name,d.description].join(" ").toLowerCase();
        d.episodes.forEach(e=>{e.cid=d.cid; e.app_id=d.app_id; live.set(e.id,{drama:d,ep:e});});
        d.versions=new Map();
        for (const e of d.episodes) d.versions.set(e.number,(d.versions.get(e.number)||0)+1);
      }
      let removed=0;
      for (const [id,pair] of selected) {
        const now=live.get(id);
        if (!now || now.ep.version!==pair.ep.version || now.ep.filename!==pair.ep.filename ||
            now.ep.number!==pair.ep.number || now.drama.key!==pair.drama.key) {
          selected.delete(id);removed++;
        } else selected.set(id,now);
      }
      for (const key of marks) if (!items.some(d=>d.key===key)) marks.delete(key);
      const current=$("language").value;
      $("language").replaceChildren(new Option("全部语言",""));
      for (const code of new Set(items.map(d=>d.language).filter(Boolean))) $("language").add(new Option(lang(code),code));
      $("language").value=current;
      $("syncTime").textContent="目录更新 "+new Date(data.as_of*1000).toLocaleTimeString("zh-CN",{hour12:false});
      $("workspace").hidden=false;
      setNotice("");
      filter(true);
      if (removed) notify(removed+" 个已选资源发生变化，请重新选择");
      else if (refresh) notify("已刷新剧库");
    } catch (err) {
      if (!auth.authenticated || /权限|登录/.test(err.message)) {
        $("workspace").hidden=true;
        stopPreview();
      }
      setNotice(err.message,true);
    } finally {
      loading=false;
      $("reload").disabled=false;
    }
  }

  function parseIds(value) {
    return [...new Set(value.trim().split(/[\s,，;；、]+/).filter(Boolean))];
  }
  function checkIds(values) {
    const known=new Set(items.map(d=>d.cid));
    const lost=values.filter(n=>!known.has(n));
    return "匹配 "+(values.length-lost.length)+" / "+values.length+" 个剧 ID"+
      (lost.length?" · 未找到 "+lost.join("、"):"");
  }
  function filter(force=false) {
    const q=$("search").value.trim().toLowerCase();
    const low=Number($("minCount").value),high=Number($("maxCount").value);
    const from=$("dateFrom").value,to=$("dateTo").value,language=$("language").value;
    const appId=$("appId").value;
    const mode=$("sort").value;
    const batch=new Set(ids);
    visible=items.filter(d=>(!batch.size || batch.has(d.cid)) &&
      (!appId || String(d.app_id)===appId) &&
      (!q || d.search.includes(q)) && (!language || language===d.language) &&
      (!from || d.created.slice(0,10)>=from) && (!to || d.created.slice(0,10)<=to) &&
      (!low || d.count>=low) && (!high || d.count<=high));
    visible.sort((a,b)=>mode==="name"?a.name.localeCompare(b.name):mode==="count"?b.count-a.count:
      b[mode].localeCompare(a[mode]));
    const count=[low,high,from,to,language,appId].filter(Boolean).length;
    $("reset").hidden=!(q||count||ids.length);
    $("filterCount").textContent=count?"· "+count:"";
    $("idsCount").textContent=ids.length?"· "+ids.length:"";
    $("matchNote").hidden=!ids.length;
    $("matchNote").textContent=ids.length?checkIds(ids):"";
    $("resultCount").textContent="("+visible.length+")";
    $("detail").hidden=!visible.length;
    $("empty").hidden=!!visible.length;
    $("empty").textContent=items.length?"没有符合条件的剧目，请调整搜索或筛选条件。":"暂无可用剧集";
    const next=visible.find(d=>d.key===active?.key)||visible[0]||null;
    if (force || next!==active) showDrama(next);
    renderList();
    sync();
  }
  function renderList() {
    const fragment=document.createDocumentFragment();
    for (const d of visible) {
      const row=node("div","drama");
      row.dataset.key=d.key;
      const mark=node("input");
      mark.type="checkbox";
      mark.setAttribute("aria-label","勾选 "+d.name);
      mark.onchange=()=>{mark.checked?marks.add(d.key):marks.delete(d.key);syncMarks();};
      const open=btn("",()=>{if (active!==d) showDrama(d);sync();},"open");
      open.title=d.name+" · 入库 "+d.created;
      const cover=node("img","cover");
      cover.alt="";cover.loading="lazy";cover.decoding="async";cover.referrerPolicy="no-referrer";
      const fallback=()=>cover.replaceWith(node("span","cover",d.cid));
      cover.onerror=fallback;
      const label=node("span","entry");
      const meta=node("small");
      meta.append(node("span","","ID "+d.cid),node("span","",lang(d.language)),node("span","",d.count+" 集"),
        node("span","","来源 "+d.app_id),node("em"));
      label.append(node("b","",d.name),meta);
      open.append(cover,label);
      if (d.cover) cover.src=d.cover;else fallback();
      row.append(mark,open);
      fragment.append(row);
    }
    if (!visible.length) fragment.append(node("div","empty","暂无匹配结果"));
    $("list").replaceChildren(fragment);
  }
  function syncMarks() {
    let visibleChecked=0;
    for (const row of $("list").querySelectorAll(".drama")) {
      const on=marks.has(row.dataset.key);
      row.querySelector("input").checked=on;
      if (on) visibleChecked++;
    }
    $("checkAll").checked=visible.length>0 && visibleChecked===visible.length;
    $("checkAll").indeterminate=visibleChecked>0 && visibleChecked<visible.length;
    $("checkAll").disabled=!visible.length;
    const hidden=marks.size-visibleChecked;
    $("markCount").textContent="勾选 "+marks.size+" 部"+(hidden?"（含其他结果 "+hidden+" 部）":"");
    $("unmark").disabled=!marks.size;
    $("addFirst").disabled=$("addAll").disabled=!marks.size;
  }
  function stopPreview() {
    previewKey++;
    video.pause();video.removeAttribute("src");video.load();
    $("play").hidden=false;$("playStatus").hidden=true;
  }
  function playMessage(message) {
    $("playStatus").hidden=!message;
    $("playStatus").textContent=message;
  }
  async function playEpisode(e) {
    if (!e) return;
    stopPreview();
    ep=e;
    syncEpisodes();
    const token=previewKey;
    $("play").hidden=true;
    playMessage("正在加载…");
    try {
      const result=await source(e);
      if (token!==previewKey) return;
      video.src=result.url;
      video.preload="metadata";
      await video.play();
      if (token===previewKey) playMessage("");
    } catch (err) {
      if (token!==previewKey) return;
      if (err.name==="NotAllowedError") {playMessage("请点击播放器继续");return;}
      playMessage(err.name==="Error"?err.message:"预览失败，点击重试");
      $("play").hidden=false;
    }
  }
  function showDrama(d) {
    stopPreview();
    active=d;
    ep=d?.episodes[0]||null;
    if (!d) return;
    if (d.cover) video.poster=d.cover;else video.removeAttribute("poster");
    $("metadata").replaceChildren(node("span","tag",lang(d.language)),node("span","","来源 "+d.app_id),node("span","","ID "+d.cid),
      node("span","",d.created.slice(0,10)+" 入库"));
    if (d.series && d.series!==d.cid) $("metadata").append(node("span","","系列码 "+d.series));
    if (items.some(other=>other!==d && other.app_id===d.app_id && other.cid===d.cid && other.language===d.language))
      $("metadata").append(node("span","",[d.country,"音轨 "+d.audio].filter(Boolean).join(" · ")));
    $("title").textContent=d.name;
    $("synopsis").classList.remove("full");
    $("synopsis").textContent=d.description || "暂无简介";
    $("more").textContent="展开简介";
    requestAnimationFrame(()=>{$("more").hidden=$("synopsis").scrollHeight<=$("synopsis").clientHeight+1;});
    $("epCount").textContent="共 "+d.count+" 集";
    $("pickMode").checked=false;
    const fragment=document.createDocumentFragment();
    for (const item of d.episodes) {
      const b=btn(fmt(item.number),()=>{if ($("pickMode").checked) toggle(item);else playEpisode(item);});
      b.title="第 "+item.number+" 集 · "+destination(d,item).filename+"\n原文件名 "+item.filename;
      b.setAttribute("aria-label",b.title);
      if (d.versions.get(item.number)>1) b.textContent+="·"+(1+d.episodes.filter(x=>x.number===item.number).indexOf(item));
      fragment.append(b);
    }
    $("episodes").replaceChildren(fragment);
    $("episodes").scrollTop=0;
    syncEpisodes();
  }
  function syncEpisodes() {
    if (!active || !ep) return;
    const index=active.episodes.indexOf(ep);
    $("currentEp").textContent="第 "+fmt(ep.number)+" 集";
    $("prev").disabled=index<=0;
    $("next").disabled=index>=active.episodes.length-1;
    let count=0;
    Array.from($("episodes").children).forEach((b,i)=>{
      const item=active.episodes[i],inCart=selected.has(item.id);
      b.classList.toggle("playing",ep===item);
      b.classList.toggle("added",inCart);
      b.setAttribute("aria-pressed",String($("pickMode").checked?inCart:ep===item));
      if (inCart) count++;
    });
    $("epHint").textContent=$("pickMode").checked?"点集号加入或移除":"点击集号预览";
    $("pickCurrent").textContent=selected.has(ep.id)?"移除本集":"加入本集";
    $("pickedCount").textContent="本剧已选 "+count+" 集";
    $("clearDrama").disabled=!count;
  }
  function sync() {
    const counts=new Map();
    for (const {drama} of selected.values()) counts.set(drama.key,(counts.get(drama.key)||0)+1);
    for (const row of $("list").querySelectorAll(".drama")) {
      const key=row.dataset.key;
      row.classList.toggle("current",key===active?.key);
      row.querySelector("em").textContent=counts.has(key)?"✓ "+counts.get(key):"";
    }
    syncMarks();
    syncEpisodes();
    $("summary").textContent=selected.size?"已选 "+counts.size+" 部剧 · "+selected.size+" 集":"下载清单";
    $("summaryHint").textContent=selected.size?"按剧分文件夹 · "+namingRule:"选择单集，或勾选多部剧批量加入";
    $("start").disabled=$("review").disabled=$("exportLinks").disabled=!selected.size;
  }
  function toggle(item) {
    if (selected.has(item.id)) selected.delete(item.id);
    else selected.set(item.id,{drama:active,ep:item});
    sync();
  }
  function add(dramas,test,rangeLimit=0) {
    const before=selected.size;
    let ambiguous=0, missing=0;
    for (const d of dramas) {
      for (const item of d.episodes) {
        if (!test(item.number)) continue;
        if (d.versions.get(item.number)>1) {ambiguous++;continue;}
        selected.set(item.id,{drama:d,ep:item});
      }
      const end=Math.min(rangeLimit,d.episodes.at(-1)?.number||0);
      if (end) missing+=end-[...d.versions.keys()].filter(n=>n<=end).length;
    }
    sync();
    const changed=selected.size-before;
    notify((changed?"已加入 "+changed+" 集":"没有新增集数")+
      (ambiguous?" · 同集有多个片源，请逐个选择":"")+(missing?" · 缺 "+missing+" 集，已跳过":""));
  }
  const marked=()=>items.filter(d=>marks.has(d.key));
  function applyRange(event) {
    event.preventDefault();
    const values=$("range").value.trim().split(/[\s,，、;；]+/).filter(Boolean);
    const options=values.map(t=>/^(\d+)(?:[-–~至](\d+))?$/.exec(t));
    if (!options.length || options.some(m=>!m||!Number.isSafeInteger(+m[1])||+m[1]<1||
        (m[2]&&(!Number.isSafeInteger(+m[2])||+m[2]<+m[1])))) {
      $("rangeError").textContent="请输入有效集号，例如 1-5, 8, 12-16";return;
    }
    const match=n=>options.some(m=>n>=+m[1] && n<=+(m[2]||m[1]));
    if (!active.episodes.some(e=>match(e.number))) {
      $("rangeError").textContent="没有匹配的集数";return;
    }
    $("rangeDialog").close();
    add([active],match,options.length===1&&+options[0][1]===1?+(options[0][2]||1):0);
  }

  function showDialog(element) {
    if (!element.open) element.showModal();
  }
  // Keep the export snapshot independent from playback and the transfer queue.
  const linkDialog=$("linkDialog");
  const formats=linkDialog.querySelectorAll("button[data-format]");
  function setExportBusy(busy) {
    for (const button of formats) button.disabled=busy;
  }
  let exportRows=[], exportController;
  function openLinks(pairs,label) {
    const unique=new Set(), groups=new Map();
    for (const {drama,ep} of pairs) {
      if (unique.has(ep.id)) continue;
      unique.add(ep.id);
      if (!groups.has(drama.key)) groups.set(drama.key,[]);
      groups.get(drama.key).push({drama,ep});
    }
    if (!unique.size) return;
    exportRows=[...groups.values()].flatMap(group=>group.sort((a,b)=>a.ep.number-b.ep.number));
    $("linkScope").textContent=label+" · "+groups.size+" 部剧 · "+exportRows.length+" 集";
    $("linkResult").textContent="";
    $("linkFailures").hidden=true;
    setExportBusy(false);
    showDialog(linkDialog);
  }
  function selectedLinks() {openLinks(selected.values(),"下载清单");}
  const inQueue=j=>j.state!=="cancelled" && j.state!=="cancelling";
  function queueLinks() {openLinks(queue.jobs.filter(inQueue),"下载中心（不含已取消任务）");}
  linkDialog.onclose=()=>{
    exportController?.abort();
    exportController=null;
    exportRows=[];
  };
  function csvCell(value) {
    let text=String(value??"");
    if (/^\s*[=+\-@]/.test(text)) text="'"+text;
    return '"'+text.replaceAll('"','""')+'"';
  }
  function saveLinks(rows,format) {
    const csv=format==="csv", aria=format==="aria2";
    const lines=csv?["剧名,剧ID,系列码,语言,集号,原文件名,下载文件名,下载链接"]:[];
    for (const {drama:d,ep:e,url} of rows) {
      const {folder,filename}=destination(d,e);
      if (csv) lines.push([d.name,d.cid,d.series,lang(d.language),e.number,e.filename,filename,url].map(csvCell).join(","));
      else if (aria) lines.push(url,"  out="+folder+"/"+filename,"  auto-file-renaming=false","  allow-overwrite=false");
      else lines.push(url);
    }
    const blob=new Blob([csv?"\uFEFF":"",lines.join("\r\n")+"\r\n"],
      {type:(csv?"text/csv":"text/plain")+";charset=utf-8"});
    const a=node("a");
    const stamp=new Date().toISOString().replace(/[-:]/g,"").slice(0,15);
    a.href=URL.createObjectURL(blob);
    a.download="掌阅短剧库_"+(aria?"aria2清单":"下载链接")+"_"+rows.length+"集_"+stamp+"Z."+(csv?"csv":"txt");
    linkDialog.append(a);
    a.click();
    a.remove();
    setTimeout(()=>URL.revokeObjectURL(a.href),60000);
  }
  async function exportLinks(format) {
    if (exportController || !exportRows.length) return;
    const controller=exportController=new AbortController();
    const {signal}=controller,rows=exportRows,good=[],bad=[];
    const result=$("linkResult"),failures=$("linkFailures");
    setExportBusy(true);
    failures.hidden=true;
    failures.open=false;
    const list=failures.querySelector("ul");
    list.replaceChildren();
    try {
      // The authenticated source endpoint accepts up to 64 resource IDs per request.
      for (let i=0;i<rows.length;i+=64) {
        const batch=rows.slice(i,i+64);
        result.textContent="正在获取链接 "+i+" / "+rows.length;
        let index;
        try {
          index=await readSources(batch.map(p=>p.ep.id),signal,true);
        } catch (err) {
          if (signal.aborted || [401,403].includes(err.status)) throw err;
          for (const p of batch) bad.push({...p,reason:"读取失败，请重试"});
          continue;
        }
        for (const p of batch) {
          const r=index.get(p.ep.id);
          if (matchesEpisode(r,p.ep) && /^https:\/\/[^\s]+$/i.test(r.url)) good.push({...p,url:r.url});
          else bad.push({...p,reason:"资源变更或不可用，请刷新剧库"});
        }
      }
      if (signal.aborted) return;
      if (good.length) saveLinks(good,format);
      result.textContent=good.length?"已生成 "+good.length+" 条下载链接"+(bad.length?"，"+bad.length+" 集未导出":""):"未获取到可用链接，未生成文件";
      if (bad.length) {
        for (const p of bad) list.append(node("li","",p.drama.name+" · 第 "+p.ep.number+" 集 · "+p.reason));
        failures.hidden=false;
      }
    } catch (err) {
      if (!signal.aborted) result.textContent="未导出。"+err.message;
    } finally {
      if (controller===exportController) {
        exportController=null;
        setExportBusy(false);
      }
    }
  }
  function openSelected() {
    queueMode="selected";
    $("drawerTitle").textContent="下载清单";
    $("drawerInfo").textContent=$("summary").textContent+" · 按剧分文件夹 · "+namingRule;
    $("drawerActions").replaceChildren(btn("清空清单",()=>{selected.clear();sync();drawer.close();}));
    const tasks=$("tasks"), scroll=tasks.scrollTop;
    tasks.replaceChildren();
    const groups=new Map();
    for (const pair of selected.values()) {
      if (!groups.has(pair.drama)) groups.set(pair.drama,[]);
      groups.get(pair.drama).push(pair.ep);
    }
    for (const [d,eps] of groups) {
      tasks.append(node("div","group",d.name+" · "+eps.length+" 集"));
      for (const item of eps.sort((a,b)=>a.number-b.number)) {
        const row=node("div","task"),name=node("div","name");
        const {folder,filename}=destination(d,item);
        name.append(node("strong","","第 "+item.number+" 集"),node("small","",filename));
        name.title=folder+" / "+filename+"\n原文件名 "+item.filename;
        row.append(name,btn("移除",()=>{
          selected.delete(item.id);sync();if (selected.size) openSelected();else drawer.close();
        },"plain"));
        tasks.append(row);
      }
    }
    $("drawerBottom").replaceChildren(btn("继续选片",()=>drawer.close()),btn("导出下载链接",selectedLinks,"tinted"),btn("选择目录并下载",start,"primary"));
    showDialog(drawer);
    tasks.scrollTop=scroll;
  }
  function picker() {
    if (!window.showDirectoryPicker) throw new Error("请用电脑版 Chrome 或 Edge 打开剧库，并允许选择文件夹");
    return window.showDirectoryPicker({id:"vivid3620",mode:"readwrite"});
  }
  function pickerError(error) {
    if (error.name==="AbortError") return;
    const msg=error.name==="NotAllowedError"?"目录未授权，请重新选择可写目录":error.message;
    if (drawer.open) $("drawerInfo").textContent=msg;
    else notify(msg);
  }
  async function start() {
    const pairs=[...selected.values()];
    if (!pairs.length) return;
    try {
      const root=await picker();
      const added=queue.add(pairs,root);
      pairs.forEach(({ep:item})=>selected.delete(item.id));
      sync();
      openQueue();
      if (added<pairs.length) $("drawerInfo").textContent="已加入 "+added+" 集，已在队列的任务未重复加入。";
    } catch (err) {pickerError(err);}
  }

  const states={waiting:"等待中",active:"下载中",paused:"已暂停",cancelling:"正在取消",cancelled:"已取消",
    saving:"正在保存",done:"已完成",error:"失败",conflict:"已跳过"};
  const finished=j=>["cancelled","done"].includes(j.state);
  const isPending=j=>!finished(j)&&j.state!=="error"&&j.state!=="conflict";
  const paused=j=>j.state==="paused"&&!j.busy;
  const pausable=j=>["active","waiting"].includes(j.state);
  let redraw=0;
  function queueChange() {
    if (!redraw) redraw=requestAnimationFrame(()=>{
      redraw=0;updateQueue();
      if (queueMode==="queue" && drawer.open) renderQueue();
    });
  }
  function updateQueue() {
    const jobs=queue.jobs;
    const activeJobs=jobs.filter(isPending).length;
    const errors=jobs.filter(j=>["error","conflict"].includes(j.state)).length;
    const complete=jobs.filter(j=>j.state==="done").length;
    const speed=jobs.reduce((a,j)=>a+(j.state==="active"?j.speed:0),0);
    $("queueCount").hidden=jobs.length===0;
    $("queueCount").textContent=(activeJobs?activeJobs+(speed?" · "+size(speed)+"/s":""):errors?errors+" 项待处理":complete?"已完成":"已取消");
    if (queueMode==="queue" && drawer.open) {
      $("drawerInfo").textContent=jobs.length?
       "完成 "+complete+" / "+jobs.length+(activeJobs?"　"+size(speed)+"/s":"")+(errors?"　"+errors+" 项待处理":"")+
       (activeJobs?"　请保持页面打开":""):"尚未添加下载任务";
      for (const j of jobs) {
        const line=$("job-"+j.key);
        if (!line) continue;
        const bar=line.querySelector("progress");
        const transferred=j.bytes+j.pendingBytes;
        if (j.size) {
          bar.max=j.size;
          bar.value=j.state==="done"?j.size:Math.min(j.size-1,transferred);
        } else bar.removeAttribute("value");
        const status=line.querySelector("small");
        const percent=j.state==="done"?100:Math.min(99,Math.floor(100*transferred/Math.max(1,j.size)));
        const progress=j.size?" · "+percent+"% · "+size(transferred)+" / "+size(j.size):"";
        status.className=j.error?"fail":"";
        status.textContent=states[j.state]+(j.error?" · "+j.error:progress)+
          (j.speed && j.state==="active"?" · "+size(j.speed)+"/s":"")+
          (j.attempts?" · 重试 "+j.attempts+" 次":"");
      }
    }
  }
  async function changeRoot(jobs) {
    try {
      const root=await picker();
      jobs.forEach(j=>queue.action(j,"resume",root));
    } catch (err) {pickerError(err);}
  }
  function renderQueue() {
    const jobs=queue.jobs;
    const actions=$("drawerActions"),list=$("tasks");
    $("exportQueue").disabled=!jobs.some(inQueue);
    const runAll=(filter,cmd)=>jobs.filter(filter).forEach(j=>queue.action(j,cmd));
    const trouble=jobs.filter(j=>["error","conflict"].includes(j.state));
    actions.replaceChildren();
    if (jobs.some(pausable)) actions.append(btn("全部暂停",()=>runAll(pausable,"pause")));
    if (jobs.some(paused)) actions.append(btn("全部继续",()=>runAll(paused,"resume"),"tinted"));
    if (jobs.some(j=>j.state==="error")) actions.append(btn("重试失败项",()=>runAll(j=>j.state==="error","resume")));
    if (trouble.length) actions.append(btn("更换目录重试",()=>changeRoot(trouble)));
    if (jobs.some(finished)) actions.append(btn("清除完成记录",()=>{queue.jobs=jobs.filter(j=>!finished(j));queueChange();}));
    const cancelable=j=>pausable(j)||j.state==="paused";
    if (jobs.some(cancelable)) actions.append(btn("取消全部",()=>{
      if (confirm("取消所有未完成的下载？已保存的文件会保留。")) runAll(cancelable,"cancel");
    },"plain"));
    // Reuse each row and update its buttons only when the task changes state.
    const keep=new Set(jobs.map(j=>"job-"+j.key));
    for (const row of Array.from(list.children)) if (!keep.has(row.id)) row.remove();
    for (const j of jobs) {
      let row=$("job-"+j.key);
      if (!row) {
        row=node("div","task");
        row.id="job-"+j.key;
        const name=node("div","name"),detail=node("strong","",j.drama.name+" · 第 "+j.ep.number+" 集");
        const path=node("small");
        path.title="原文件名 "+j.ep.filename;
        const bar=node("progress");
        bar.setAttribute("aria-label",j.filename);
        name.append(detail,node("small"),bar,path);
        row.append(name,node("div","line"));
        list.append(row);
      }
      const state=j.state+String(j.busy);
      if (row.dataset.state===state) continue;
      row.dataset.state=state;
      row.querySelector("small:last-child").textContent=[j.root.name,j.folder,j.filename].filter(Boolean).join(" / ");
      const ops=row.lastElementChild;
      ops.replaceChildren();
      if (pausable(j)) ops.append(btn("暂停",()=>queue.action(j,"pause")));
      if (paused(j)) ops.append(btn("继续",()=>queue.action(j,"resume"),"tinted"));
      if (j.state==="error") ops.append(btn("重试",()=>queue.action(j,"resume")));
      if (["error","conflict"].includes(j.state)) ops.append(btn("换目录",()=>changeRoot([j])));
      if (cancelable(j)||["error","conflict"].includes(j.state))
        ops.append(btn(isPending(j)?"取消":"移除",()=>queue.action(j,"cancel"),"plain"));
    }
    updateQueue();
  }
  function openQueue() {
    if (queueMode!=="queue") $("tasks").replaceChildren();
    queueMode="queue";
    $("drawerTitle").textContent="下载中心";
    const exportButton=btn("导出下载链接",queueLinks,"tinted");
    exportButton.id="exportQueue";
    $("drawerBottom").replaceChildren(exportButton,btn("继续选片",()=>drawer.close(),"primary"));
    showDialog(drawer);
    renderQueue();
  }
  let stamp=performance.now();
  setInterval(()=>{
    if (!queue.jobs.length) return;
    const now=performance.now(),elapsed=Math.max(1,now-stamp);
    for (const j of queue.jobs) {
      j.speed=j.state==="active"?(j.received-(j.lastReceived||0))*1000/elapsed:0;
      j.lastReceived=j.received;
    }
    stamp=now;
    updateQueue();
  },850);

  $("checkAll").onchange=()=>{
    for (const d of visible) $("checkAll").checked?marks.add(d.key):marks.delete(d.key);
    syncMarks();
  };
  $("unmark").onclick=()=>{marks.clear();syncMarks();};
  $("addFirst").onclick=()=>{
    const n=Number($("first").value);
    if (!Number.isSafeInteger(n) || n<1) return notify("请输入大于零的整数");
    add(marked(),i=>i<=n,n);
  };
  $("addAll").onclick=()=>add(marked(),()=>true);
  $("pickCurrent").onclick=()=>toggle(ep);
  $("pickAll").onclick=()=>add([active],()=>true);
  $("clearDrama").onclick=()=>{active.episodes.forEach(e=>selected.delete(e.id));sync();};
  $("pickMode").onchange=syncEpisodes;
  $("pickRange").onclick=()=>{
    $("rangeDrama").textContent=active.name+" · 共 "+active.count+" 集";
    $("rangeError").textContent="";
    $("range").value="";
    showDialog($("rangeDialog"));
    $("range").focus();
  };
  $("firstN").onclick=()=>{$("range").value="1-3";};
  $("rangeForm").onsubmit=applyRange;
  $("play").onclick=()=>playEpisode(ep);
  video.onplaying=()=>playMessage("");
  video.onerror=()=>{
    if (!video.hasAttribute("src")) return;
    playMessage("预览未能加载，请重试或切换集数");
    $("play").hidden=false;
  };
  $("next").onclick=()=>playEpisode(active.episodes[active.episodes.indexOf(ep)+1]);
  $("prev").onclick=()=>playEpisode(active.episodes[active.episodes.indexOf(ep)-1]);
  $("more").onclick=()=>{$("more").textContent=$("synopsis").classList.toggle("full")?"收起简介":"展开简介";};
  $("openIds").onclick=()=>{
    $("idText").value=ids.join("\n");
    $("idInfo").textContent=ids.length?checkIds(ids):"";
    showDialog($("idsDialog"));
    $("idText").focus();
  };
  $("idText").oninput=()=>{
    const values=parseIds($("idText").value);
    $("idInfo").textContent=values.length?checkIds(values):"";
  };
  $("idApply").onclick=()=>{
    ids=parseIds($("idText").value);
    $("search").value="";
    $("idsDialog").close();
    filter();
  };
  $("idClear").onclick=()=>{ids=[];$("idsDialog").close();filter();};
  $("search").onpaste=event=>{
    const raw=event.clipboardData.getData("text");
    if (/^\s*\d+[\s,，;；、]+[\d\s,，;；、]+$/.test(raw) && parseIds(raw).length>1) {
      event.preventDefault();
      ids=parseIds(raw);
      $("search").value="";
      filter();
    }
  };
  const inputs=["search","minCount","maxCount","dateFrom","dateTo","language","appId"];
  for (const key of [...inputs,"sort"]) $(key).oninput=()=>filter();
  $("reset").onclick=()=>{inputs.forEach(k=>{$(k).value="";});ids=[];filter();};
  $("toggleFilters").onclick=()=>{
    $("filters").hidden=!$("filters").hidden;
    $("toggleFilters").setAttribute("aria-expanded",String(!$("filters").hidden));
  };
  $("toggleNav").onclick=()=>document.body.classList.toggle("fold");
  $("retryLoad").onclick=$("reload").onclick=()=>boot(true);
  $("authBtn").onclick=()=>UiTopbar.handleAuthAction({auth});
  $("start").onclick=start;
  $("exportLinks").onclick=selectedLinks;
  for (const button of formats) button.onclick=()=>exportLinks(button.dataset.format);
  $("review").onclick=openSelected;
  $("showQueue").onclick=openQueue;
  document.querySelectorAll("[data-close]").forEach(b=>b.onclick=()=>b.closest("dialog").close());
  document.addEventListener("keydown",event=>{
    if (event.key==="/" && !event.ctrlKey && !event.metaKey && !document.querySelector("dialog[open]") &&
        !["INPUT","TEXTAREA","SELECT"].includes(event.target.tagName)) {
      event.preventDefault();$("search").focus();$("search").select();
    }
  });
  window.addEventListener("beforeunload",event=>{
    if (!queue.jobs.some(isPending)) return;
    event.preventDefault();event.returnValue="";
  });
  boot();
})();
