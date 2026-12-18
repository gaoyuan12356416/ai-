(() => {
  "use strict";
  const P=window.XVideoPublish,$=P.$,e=P.esc;
  let current="manual",languages=[],dirty=false,selected=new Map(),candidateIds=[],pairs=new Map(),times={},processing="original",active="",operation=P.uid(),recordCursor="",recordNext="",recordStack=[],generation=0;
  const key=(m,a)=>`${m}::${a}`,material=id=>selected.get(String(id)),pairRows=()=>[...selected.keys()].flatMap(mid=>candidateIds.map(aid=>pairs.get(key(mid,aid))).filter(Boolean));
  const languageKey=value=>{const code=String(value || "").trim().toLowerCase().replace(/_/g,"-");return ({pt:"pt-br",jp:"ja"})[code] || code;};
  const sameLanguage=(left,right)=>!!languageKey(left)&&languageKey(left)===languageKey(right);
  const label=code=>languages.find(x=>sameLanguage(x.value,code))?.label || code || "未设置";
  const options=()=>'<option value="">全部语言</option>'+languages.map(x=>`<option value="${e(x.value)}">${e(x.label)}</option>`).join("");
  const avatar=a=>`<div class="xp-avatar">${P.url(a?.profile_image_url)?`<img src="${e(P.url(a.profile_image_url))}" alt="" loading="lazy" referrerpolicy="no-referrer">`:e((a?.display_name || a?.username || "X").slice(0,1))}</div>`;
  const count=()=>{const rows=pairRows();return {materials:selected.size,accounts:new Set(rows.map(p=>p.account_id)).size,tasks:rows.length,unassigned:[...selected.keys()].filter(mid=>!rows.some(p=>p.material_id===mid)).length};};
  const summary=()=>{const c=count();return `<span>视频 <strong>${c.materials}</strong></span><span>涉及账号 <strong>${c.accounts}</strong></span><span>帖子 <strong>${c.tasks}</strong></span><span>未分配 <strong>${c.unassigned}</strong></span>`;};
  const touch=()=>{dirty=true;operation=P.uid();if($("xpDraftStatus"))$("xpDraftStatus").textContent="有未保存的修改";P.error("xpManualError","");};
  const exportDraft=()=>({schema:1,material_ids:[...selected.keys()],materials:[...selected.values()],account_ids:candidateIds,pairs:pairRows(),material_schedules_local:{...times},processing_mode:processing,active_pair:active});
  const restore=d=>{if(!d || d.schema!==1)return;const ids=(d.material_ids || []).map(String);selected=new Map((d.materials || []).filter(m=>ids.includes(String(m.material_id))).map(m=>[String(m.material_id),m]));for(const id of ids)if(!selected.has(id))selected.set(id,{material_id:id,material_name:`素材 ${id}`,language:""});candidateIds=[...new Set((d.account_ids || []).map(String))];pairs=new Map((d.pairs || []).filter(p=>selected.has(String(p.material_id))&&candidateIds.includes(String(p.account_id))).map(p=>[key(p.material_id,p.account_id),p]));times={...(d.material_schedules_local || {})};processing=d.processing_mode || "original";active=d.active_pair || "";};
  const prune=()=>{for(const [k,p] of pairs)if(!selected.has(p.material_id)||!candidateIds.includes(p.account_id))pairs.delete(k);if(!pairs.has(active))active=pairRows()[0]?key(pairRows()[0].material_id,pairRows()[0].account_id):"";};
  async function accepted(result){lastRepair=[];dirty=false;selected=new Map();candidateIds=[];pairs=new Map();times={};active="";operation=P.uid();await P.post("/draft",{draft:null}).catch(()=>{});await navigate("records",result.batch_id || result.batch?.batch_id);}
  P.accepted=accepted;
  async function previewVideo(m){const url=P.url(m?.preview_url);if(!url){P.toast("此素材暂未提供可预览视频地址。");return;}const modal=P.dialog("xpVideo",m.material_name || "视频预览",`<video class="xp-video" controls preload="metadata" src="${e(url)}"></video>`);modal.addEventListener("close",()=>{const video=modal.querySelector("video");video.pause();video.removeAttribute("src");video.load();});}
  async function picker(){
    let staged=new Map(selected),items=[],cursor="",next="",stack=[],reading=false,gen=0;
    const modal=P.dialog("xpMaterialPicker","选择素材（可多选）",`<div id="xpPickerError" class="xp-error" hidden></div><div class="xp-filters"><select class="xp-input" id="xpMaterialProduct" aria-label="选择产品"><option value="all">全部产品</option><option value="moboreels">Moboreels</option><option value="MoboShort">MoboShort</option><option value="Drama-社媒专用素材">Drama-社媒专用素材</option><option value="Dramawave">Dramawave</option></select><input class="xp-input" id="xpMaterialSearch" type="search" aria-label="搜索素材" placeholder="素材原始 ID（多个用空格或半角逗号隔开）、剧名或素材名称"><select class="xp-input" id="xpMaterialLanguage" aria-label="素材语言">${options()}</select><button class="xp-button" id="xpSearchMaterials">搜索</button></div><div class="xp-actions"><span id="xpPickerCount"></span><button id="xpSelectPage" class="xp-button small">全选本页</button><button id="xpClearPage" class="xp-button small">取消本页</button></div><div id="xpMaterialChoices" class="xp-picker-list"></div><div class="xp-actions"><button class="xp-button small" id="xpMaterialPrev">上一页</button><button class="xp-button small" id="xpMaterialNext">下一页</button><span class="xp-muted">点击搜索后查询；留空可浏览所选产品。素材原始 ID 支持多个，用空格或半角逗号隔开，自动去重，最多 200 个；精确 ID 不限产品，缺少时长时自动读取视频参数。切换产品、翻页和搜索保留选择，最多 200 条。</span></div>`,`<button class="xp-button" data-xp-close>取消</button><button id="xpUseMaterials" class="xp-button primary">使用所选素材</button>`);
    const lock=()=>{if(!modal.isConnected)return;["xpSearchMaterials","xpMaterialProduct","xpMaterialSearch","xpMaterialLanguage","xpSelectPage","xpClearPage","xpUseMaterials"].forEach(id=>$(id).disabled=reading);$("xpMaterialPrev").disabled=reading||!stack.length;$("xpMaterialNext").disabled=reading||!next;$("xpPickerCount").textContent=`已选 ${staged.size} 条`;};
    const reset=()=>{cursor="";next="";stack=[];items=[];P.error("xpPickerError","");$("xpMaterialChoices").innerHTML='<div class="xp-empty">请选择产品或输入完整素材 ID，点击“搜索”后查询。</div>';lock();};
    const paint=()=>{$("xpMaterialChoices").innerHTML=items.map(m=>`<div class="xp-pick"><input type="checkbox" aria-label="选择素材 ${e(m.material_id)}" data-pick="${e(m.material_id)}" ${staged.has(String(m.material_id))?"checked":""}>${P.url(m.thumbnail_url)?`<img src="${e(P.url(m.thumbnail_url))}" alt="" loading="lazy">`:""}<div><strong>${e(m.material_name)}</strong><small>${e(m.drama_name)} · ${e(label(m.language))}</small><small>ID ${e(m.material_id)} · ${Number(m.duration_seconds || 0)} 秒${Number(m.duration_seconds)>1200?" · 超过 1200 秒，仅限会员账号":""}</small></div><button class="xp-button small" data-preview="${e(m.material_id)}">预览</button></div>`).join("") || '<div class="xp-empty">没有符合条件的素材</div>';lock();};
    const load=async()=>{if(reading)return;const version=++gen;reading=true;lock();$("xpMaterialChoices").innerHTML='<div class="xp-empty">正在查询…</div>';P.error("xpPickerError","");try{const data=await P.api("/materials?"+new URLSearchParams({q:$("xpMaterialSearch").value.trim(),product:$("xpMaterialProduct").value,language:$("xpMaterialLanguage").value,cursor,limit:"50"}));if(!modal.isConnected||version!==gen)return;items=(data.items || []).map(m=>({...m,material_id:String(m.material_id)}));next=data.next_cursor || "";paint();if(!items.length&&data.empty_reason)$("xpMaterialChoices").textContent=data.empty_reason;}catch(error){items=[];next="";P.error("xpPickerError",error);$("xpMaterialChoices").innerHTML='<div class="xp-empty">查询未完成，已选项保留。请重试。</div>';}finally{reading=false;lock();}};
    $("xpMaterialProduct").value="all";$("xpMaterialProduct").onchange=reset;$("xpSearchMaterials").onclick=()=>{cursor="";stack=[];load();};$("xpMaterialLanguage").onchange=reset;$("xpMaterialSearch").oninput=reset;$("xpMaterialSearch").onkeydown=event=>{if(event.key==="Enter"){$("xpSearchMaterials").click();event.preventDefault();}};$("xpMaterialNext").onclick=()=>{stack.push(cursor);cursor=next;load();};$("xpMaterialPrev").onclick=()=>{cursor=stack.pop() || "";load();};$("xpMaterialChoices").onchange=event=>{const id=event.target.dataset.pick;if(id){event.target.checked?staged.set(id,items.find(m=>m.material_id===id)):staged.delete(id);lock();}};$("xpMaterialChoices").onclick=event=>{const b=event.target.closest("[data-preview]");if(b)previewVideo(items.find(m=>m.material_id===b.dataset.preview));};$("xpSelectPage").onclick=()=>{items.forEach(m=>staged.set(m.material_id,m));paint();};$("xpClearPage").onclick=()=>{items.forEach(m=>staged.delete(m.material_id));paint();};$("xpUseMaterials").onclick=()=>{if(staged.size>200){P.error("xpPickerError","最多选择 200 条素材。");return;}selected=staged;for(const id of Object.keys(times))if(!selected.has(id))delete times[id];prune();touch();modal.close();renderManual();};reset();
  }
  function renderMaterials(){
    $("xpSelectedMaterials").innerHTML=[...selected.values()].map(m=>`<article class="xp-material">${P.url(m.thumbnail_url)?`<img class="xp-material-thumb" src="${e(P.url(m.thumbnail_url))}" alt="">`:""}<div><strong>${e(m.material_name || m.material_id)}</strong><p class="xp-muted">${e(m.material_id)} · ${e(label(m.language))} · ${Number(m.duration_seconds || 0)} 秒${Number(m.duration_seconds)>1200?" · 超过 1200 秒，仅限会员账号":""}</p><div class="xp-actions"><button class="xp-button small" data-video="${e(m.material_id)}">预览</button><button class="xp-button small" data-move="${e(m.material_id)}" data-direction="-1">上移</button><button class="xp-button small" data-move="${e(m.material_id)}" data-direction="1">下移</button><button class="xp-button small" data-remove="${e(m.material_id)}">移除</button></div></div><label class="xp-field">发布时间（北京时间）<input type="datetime-local" data-material-time="${e(m.material_id)}" value="${e(times[m.material_id] || "")}"><small class="xp-muted">留空立即发布；早于可投放时间会自动顺延；同素材所有账号共用</small></label></article>`).join("") || '<div class="xp-empty">请先选择本批视频</div>';
  }
  function durationReason(a,m){
    const duration=Number(m?.duration_seconds || 0);
    if(duration<=1200 || !Number.isFinite(duration))return "";
    return ["basic","premium","premium_plus"].includes(a?.subscription_type)?"":`素材 ${duration} 秒，超过 1200 秒；${a?.subscription_type==="none"?"当前账号无会员资格":"当前账号会员资格未知"}，请选择会员账号`;
  }
  function membership(a){return ({basic:"Basic 会员",premium:"Premium 会员",premium_plus:"Premium+ 会员",none:"无会员 · 最长 1200 秒"})[a?.subscription_type] || "会员未知 · 最长 1200 秒";}
  function renderCandidates(){
    $("xpCandidateAccounts").innerHTML=P.accounts.map(a=>{const reason=P.reason(a);return `<label class="xp-pick ${reason?"xp-disabled":""}"><input type="checkbox" data-candidate="${e(a.account_id)}" ${candidateIds.includes(a.account_id)?"checked":""} ${reason?"disabled":""}>${avatar(a)}<div><strong>${e(a.display_name || a.username)}</strong><small>@${e(a.username)} · ${e(label(a.language))}</small><small>${e(reason || membership(a))}</small></div></label>`;}).join("") || '<div class="xp-empty">尚无自己的已授权 X 账号，请先前往 X 账号授权。</div>';
  }
  function renderPairs(){
    const lang=$("xpPairLanguage").value,only=$("xpUnassigned").checked;
    $("xpPairRows").innerHTML=[...selected.values()].filter(m=>(!lang||sameLanguage(m.language,lang))&&(!only||!pairRows().some(p=>p.material_id===m.material_id))).map(m=>`<article class="xp-pair"><h3>${e(m.material_name || m.material_id)} <span class="xp-muted">${e(label(m.language))}${Number(m.duration_seconds)>1200?" · 超过 1200 秒，仅限会员账号":""}</span></h3><div class="xp-pair-grid">${candidateIds.map(id=>{const a=P.account(id),reason=P.reason(a)||(!sameLanguage(a?.language,m.language)?"剧语言不匹配":"")||durationReason(a,m);return `<label class="${reason?"xp-disabled":""}"><input type="checkbox" data-pair-material="${e(m.material_id)}" data-pair-account="${e(id)}" ${pairs.has(key(m.material_id,id))?"checked":""} ${reason&&!pairs.has(key(m.material_id,id))?"disabled":""}><span>${e(a?.display_name || a?.username || id)}<small class="xp-muted">${reason?" · "+e(reason):""}</small></span></label>`;}).join("") || '<span class="xp-muted">请先选择本批候选账号</span>'}</div></article>`).join("") || '<div class="xp-empty">没有符合筛选条件的素材</div>';
    $("xpSummary").innerHTML=summary();$("xpFooterSummary").innerHTML=summary();
  }
  function previewCaption(){const p=pairs.get(active),m=p&&material(p.material_id),a=p&&P.account(p.account_id);const caption=p?String(p.caption_template || "").replace(/\{\{m_url\}\}/g,"【提交后生成 Moboreels 推广短链】").replace(/\{(name|desc|url)\}/g,(_,macro)=>({name:m?.drama_name || m?.material_name || "【缺少剧名】",desc:m?.drama_description || "【简介由服务端预检核对】",url:"【提交后生成独立短链】"}[macro])):"建立配对后预览本条 X 帖文";$("xpXPreview").innerHTML=`<header>${avatar(a)}<div><strong>${e(a?.display_name || "X 帖子预览")}</strong><small class="xp-muted"> @${e(a?.username || "account")}</small></div><strong style="margin-left:auto">𝕏</strong></header><p>${e(caption)}</p><div class="xp-x-video">${P.url(m?.thumbnail_url)?`<img src="${e(P.url(m.thumbnail_url))}" alt="视频封面">`:e(m?.material_name || "视频")}</div><p class="xp-muted">Moboreels 发布仅允许当前剧库已上架的剧目；未匹配、已下架或状态无法核实时会拦截，执行前再次校验。文案与账号资格由服务端再次核对；动态短链会在发布时生成。</p>`;showLinkWarning();}
  function renderCaption(){prune();const rows=pairRows();$("xpCaptionPair").innerHTML=rows.map(p=>`<option value="${e(key(p.material_id,p.account_id))}">${e(material(p.material_id)?.material_name || p.material_id)} → ${e(P.account(p.account_id)?.display_name || p.account_id)}</option>`).join("") || '<option value="">请先手工建立配对</option>';$("xpCaptionPair").value=active;$("xpCaption").value=pairs.get(active)?.caption_template || "";$("xpCaption").disabled=!pairs.has(active);$("xpResetCaption").disabled=!pairs.has(active);previewCaption();}
  // Work on the manual editor's pairs only. No link requests or changes to account defaults.
  const fixedLink = /(?<![a-z0-9_.@/?=&%-])(?:https?:\/\/|(?<!:)\/\/)?(?:(?:gy\.g2flow\.com|ai\.yingliangads\.com)\/(?:s\/\d+|s2l(?:-tag|\/(?:tt|tt-auto|fb|facebook|youtube))?\/\d+\.html|m\/[\w-]+)|(?:t\.co|bit\.ly|tinyurl\.com|reels\.cdreader\.com)\/[\w-]+)\/?(?:[?#][a-z0-9_~%=&+./-]*[a-z0-9_~%=&+/-])?(?![\w/-]|\.[a-z0-9])/gi;
  let lastRepair = [];

  function findTitle(text, titles) {
    // Prefer explicit title fields, including the localized X format "【日本語】…：劇名".
    const candidates = [];
    const label = /^\s*(?:剧名|劇名|片名|剧目|ドラマ名|作品名|タイトル|drama(?:\s+(?:name|title))?|title|series(?:\s+name)?|título|judul|titre|【[^】\n]{1,20}】[^:：\n]{0,70})\s*[:：]\s*/i;
    for (const line of text.matchAll(/[^\r\n]+/g)) {
      const prefix = line[0].match(label)?.[0];
      const quotes = [...line[0].matchAll(/《([^《》\n]+)》|「([^「」\n]+)」|『([^『』\n]+)』/g)];
      if (quotes.length) {
        for (const q of quotes) {
          const title = q[0].slice(1,-1);
          if (title.trim() && !/[{}]|https?:/i.test(title))
            candidates.push({title,start:line.index+q.index+1});
        }
      } else if (prefix) {
        const title = line[0].slice(prefix.length).split(/[#＃@]|\{(?:url|desc)\}|\{\{m_url\}\}/)[0].trimEnd();
        if (title && !/https?:|[{}]/i.test(title)) candidates.push({title,start:line.index+prefix.length});
      }
    }
    if (candidates.length) return candidates.length===1 ? candidates[0] : null;
    // A pasted caption can mention a different drama in the batch. Match whole
    // names, never part of a Latin word, a URL, a hashtag or an existing macro.
    const plain = text.replace(/https?:\/\/\S+|[#＃@]\S+|\{[^{}]+\}/gi,s=>" ".repeat(s.length));
    for (const title of titles) {
      const start = plain.indexOf(title);
      if (start<0 || plain.indexOf(title,start+title.length)>=0) continue;
      if (/^\w/.test(title) && /\w/.test(plain[start-1] || "")) continue;
      if (/\w$/.test(title) && /\w/.test(plain[start+title.length] || "")) continue;
      candidates.push({title,start});
    }
    return candidates.length===1 ? candidates[0] : null;
  }

  function linkIssues() {
    const issues = [];
    const titles = [...new Set([...selected.values()].map(m=>m.drama_name?.trim()).filter(Boolean))];
    for (const p of pairs.values()) {
      const before = p.caption_template || "";
      let hasLink = before.includes("{url}") || before.includes("{{m_url}}");
      const links = [];
      let after = before.replace(fixedLink, link=>{
        links.push(link);
        if (hasLink) return "";
        hasLink = true;
        return "{url}";
      });
      if (!links.length) continue;
      const found = after.includes("{name}") ? null : findTitle(after,titles);
      const title = found?.title || "";
      if (found) after = after.slice(0,found.start)+"{name}"+after.slice(found.start+title.length);
      issues.push({p,before,after,link:links[0],title,needsReview:!after.includes("{name}")});
    }
    return issues;
  }

  function repairLinks(issues) {
    lastRepair = issues;
    for (const issue of issues) issue.p.caption_template = issue.after;
    const first = issues.find(i=>i.needsReview) || issues[0];
    active = key(first.p.material_id,first.p.account_id);
    touch();
    renderCaption();
  }

  function showLinkWarning() {
    const box = $("xpLinkWarning");
    if (!box) return;
    const issues = linkIssues();
    const here = issues.find(i=>i.p===pairs.get(active));
    const sample = here || issues[0];
    const canUndo = lastRepair.length && lastRepair.every(({p,after})=>
      pairs.get(key(p.material_id,p.account_id))===p && p.caption_template===after);
    if (!canUndo) lastRepair = [];
    box.hidden = !issues.length && !canUndo;
    if (box.hidden) { box.innerHTML=""; return; }
    box.classList.toggle("xp-link-fixed",!issues.length);
    const controls = [];
    const lines = [];
    if (issues.length) {
      lines.push("<strong>"+(here?"本条含固定短链":"其他配对含固定短链")+" · 共 "+issues.length+" 条</strong>");
      lines.push("固定短链可能跳到其他剧目，收入也可能记到旧帖。");
      lines.push("<code>"+e(sample.link)+"</code> → "+(sample.after.includes("{{m_url}}")?"{{m_url}}":"{url}"));
      if (sample.title) lines.push("《"+e(sample.title)+"》 → {name}");
      const unknown = issues.filter(i=>i.needsReview).length;
      if (unknown) lines.push(unknown+" 条未识别出剧名，只替换链接。可选中原剧名后点 {name}。");
      if (here) controls.push('<button type="button" class="xp-button small primary" id="xpFixOne">一键替换本条链接和剧名</button>');
      else controls.push('<button type="button" class="xp-button small" id="xpFindLink">查看文案</button>');
      if (!here || issues.length>1) controls.push('<button type="button" class="xp-button small" id="xpFixAll">替换全部 '+issues.length+' 条</button>');
    }
    if (canUndo) {
      const missing = lastRepair.filter(i=>i.needsReview).length;
      lines.push("已替换 "+lastRepair.length+" 条文案"+(missing?"，还有 "+missing+" 条需核对剧名。":"。"));
      controls.push('<button type="button" class="xp-button small" id="xpUndoFix">撤销替换</button>');
    }
    box.innerHTML = lines.map(line=>"<div>"+line+"</div>").join("")+'<div class="xp-actions">'+controls.join("")+'</div>';
    if ($("xpFixOne")) $("xpFixOne").onclick=()=>repairLinks([here]);
    if ($("xpFixAll")) $("xpFixAll").onclick=()=>repairLinks(issues);
    if ($("xpFindLink")) $("xpFindLink").onclick=()=>{
      active=key(sample.p.material_id,sample.p.account_id);
      renderCaption();
      $("xpCaption").focus();
    };
    if ($("xpUndoFix")) $("xpUndoFix").onclick=()=>{
      for (const {p,before} of lastRepair) p.caption_template=before;
      lastRepair=[];
      touch();
      renderCaption();
    };
  }

  async function reviewManual() {
    try {
      if (P.pending("batch")) { P.showPending(accepted); return; }
      await P.refreshAccounts();
      if (current!=="manual") return;
      renderCandidates();
      renderPairs();
      const request = payload();
      const issues = linkIssues();
      const preview = await P.post("/preflight",request);
      if (current!=="manual" || operation!==request.idempotency_key) {
        P.toast("文案或配对已变更，请重新核对。");
        return;
      }
      P.confirm(preview,request.idempotency_key,accepted);
      if (!issues.length) return;
      const modal = $("xpConfirmation");
      const notice = modal.querySelector(".xp-notice");
      const missing = issues.filter(i=>i.needsReview).length;
      notice.classList.add("xp-link-warning");
      notice.innerHTML = '<strong>有 '+issues.length+' 条文案含固定短链</strong>'+
        '<div>直接提交将保留旧链接，可能跳错剧目或把收入记到旧帖。替换后将重新核对，不会直接发布。</div>'+
        (missing?'<div>'+missing+' 条未识别出剧名，只替换链接，请另行核对。</div>':'')+
        '<div class="xp-actions"><button type="button" class="xp-button small primary" id="xpReviewFix">一键替换链接和剧名并重新核对</button></div>';
      $("xpConfirmSubmit").textContent = "保留固定链接并提交 "+(preview.items?.length || 0)+" 条";
      $("xpReviewFix").onclick=()=>{
        modal.close();
        modal.remove();
        if (operation!==request.idempotency_key || current!=="manual") return;
        repairLinks(issues);
        return P.busy($("xpReviewPublish"),reviewManual);
      };
    } catch (error) { P.error("xpManualError",error); }
  }

  function renderManual(){
    $("xpContent").innerHTML=`<div id="xpManualError" class="xp-error" role="alert" hidden></div><fieldset class="xp-fields"><section class="xp-panel"><div class="xp-section-head"><div><h2><b>01</b>选择素材</h2><p>视频可跨页多选、排序，并逐条设置北京时间。</p></div><button id="xpChooseMaterials" class="xp-button primary">选择素材</button></div><div id="xpSelectedMaterials"></div></section><section class="xp-panel"><div class="xp-section-head"><div><h2><b>02</b>选择账号</h2><p>这里只选择本批候选账号，不会自动建立任何配对。</p></div><button id="xpRefreshAccounts" class="xp-button">刷新账号</button></div><div id="xpCandidateAccounts" class="xp-candidates"></div></section><section class="xp-panel"><div class="xp-section-head"><div><h2><b>03</b>指定对应关系</h2><p>每个勾选代表一条帖子；每条素材的目标账号全部手工指定；超过 1200 秒仅可选择会员账号。</p></div></div><div class="xp-statline" id="xpSummary"></div><div class="xp-filters"><select class="xp-input" id="xpPairLanguage" aria-label="配对语言">${options()}</select><label class="xp-check"><input type="checkbox" id="xpUnassigned">只看未分配素材</label></div><div id="xpPairRows"></div></section><section class="xp-panel"><div class="xp-section-head"><div><h2><b>04</b>编辑发布文案</h2><p>每个配对独立保存，切换不会丢失输入。</p></div></div><label class="xp-field">当前配对<select id="xpCaptionPair"></select></label><div class="xp-caption-layout"><div><label class="xp-field">本条帖文<textarea id="xpCaption" rows="8" aria-describedby="xpLinkWarning"></textarea></label><div id="xpLinkWarning" class="xp-notice xp-link-warning" role="status" hidden></div>${P.macros("xpCaption")}<button id="xpResetCaption" class="xp-button small">恢复此账号当前默认文案</button></div><article id="xpXPreview" class="xp-x-preview"></article></div></section><section class="xp-panel"><div class="xp-section-head"><div><h2><b>05</b>视频加工</h2><p>后台按冻结的选择处理视频；实际执行时间可能受队列顺序影响。</p></div></div><div class="xp-grid2"><label class="xp-pick"><input name="xpProcessing" type="radio" value="original" ${processing==="original"?"checked":""}><div><strong>原片发布</strong><small>使用通过发布校验的原视频</small></div></label><label class="xp-pick"><input name="xpProcessing" type="radio" value="random_overlay" ${processing==="random_overlay"?"checked":""}><div><strong>随机加工</strong><small>使用现有视频加工流程</small></div></label></div></section></fieldset><footer class="xp-footer"><div><div class="xp-statline" id="xpFooterSummary"></div><span class="xp-muted" id="xpDraftStatus">${dirty?"有未保存的修改":"草稿保存到当前登录账号"}</span></div><div class="xp-actions"><button id="xpSaveDraft" class="xp-button">保存草稿</button><button id="xpReviewPublish" class="xp-button primary">核对发布</button></div></footer>`;
    renderMaterials();renderCandidates();renderPairs();renderCaption();
    $("xpChooseMaterials").onclick=()=>picker().catch(error=>P.error("xpManualError",error));$("xpRefreshAccounts").onclick=event=>P.busy(event.target,async()=>{try{await P.refreshAccounts();renderCandidates();renderPairs();renderCaption();P.toast("账号已刷新；本次编辑文案保留");}catch(error){P.error("xpManualError",error);}});
    $("xpSelectedMaterials").oninput=event=>{const id=event.target.dataset.materialTime;if(id){times[id]=event.target.value;touch();}};$("xpSelectedMaterials").onclick=event=>{const button=event.target.closest("button");if(!button)return;if(button.dataset.video)previewVideo(material(button.dataset.video));if(button.dataset.remove){selected.delete(button.dataset.remove);delete times[button.dataset.remove];prune();touch();renderManual();}if(button.dataset.move){const entries=[...selected],i=entries.findIndex(([id])=>id===button.dataset.move),j=i+Number(button.dataset.direction);if(j>=0&&j<entries.length){[entries[i],entries[j]]=[entries[j],entries[i]];selected=new Map(entries);touch();renderManual();}}};
    $("xpCandidateAccounts").onchange=event=>{const id=event.target.dataset.candidate;if(id){candidateIds=event.target.checked?[...new Set([...candidateIds,id])]:candidateIds.filter(x=>x!==id);prune();touch();renderPairs();renderCaption();}};$("xpPairRows").onchange=event=>{const mid=event.target.dataset.pairMaterial,aid=event.target.dataset.pairAccount;if(!mid||!aid)return;const k=key(mid,aid),a=P.account(aid);if(event.target.checked)pairs.set(k,{material_id:mid,account_id:aid,caption_template:a.caption_template || "",config_version:a.config_version ?? 0});else pairs.delete(k);touch();renderPairs();renderCaption();};$("xpPairLanguage").onchange=renderPairs;$("xpUnassigned").onchange=renderPairs;$("xpCaptionPair").onchange=event=>{active=event.target.value;renderCaption();};$("xpCaption").oninput=event=>{const p=pairs.get(active);if(p){p.caption_template=event.target.value;touch();previewCaption();}};$("xpResetCaption").onclick=()=>{const p=pairs.get(active),a=p&&P.account(p.account_id);if(a){p.caption_template=a.caption_template || "";p.config_version=a.config_version ?? 0;touch();renderCaption();}};document.querySelectorAll('[name="xpProcessing"]').forEach(input=>input.onchange=()=>{processing=input.value;touch();});$("xpContent").onclick=event=>{const macro=event.target.closest("[data-xp-macro]");if(macro)P.insertMacro(macro);};
    $("xpSaveDraft").onclick=event=>P.busy(event.target,async()=>{try{await P.post("/draft",{draft:exportDraft()});dirty=false;$("xpDraftStatus").textContent="草稿已保存";P.toast("草稿已保存到当前账号");}catch(error){P.error("xpManualError",error);}});
    $("xpReviewPublish").onclick=event=>P.busy(event.target,reviewManual);
  }
  function payload(){
    const c=count();if(!c.materials)throw new Error("请至少选择一条视频。");if(c.unassigned)throw new Error(`还有 ${c.unassigned} 条视频未分配账号，请手工勾选目标账号。`);if(!c.tasks || c.tasks>200)throw new Error("每批需有 1–200 条帖子。");const rows=pairRows();
    for(const p of rows){const a=P.account(p.account_id),m=material(p.material_id),reason=P.reason(a)||(!sameLanguage(a.language,m.language)?"剧语言不匹配":"")||durationReason(a,m)||P.templateError(p.caption_template);if(reason){active=key(p.material_id,p.account_id);renderCaption();throw new Error(`${m.material_name || p.material_id} → ${a?.display_name || p.account_id}：${reason}`);}}
    const schedules={};for(const mid of selected.keys()){const local=times[mid] || "",stamp=local?P.parseTime(local):null;if(local&&(!Number.isFinite(stamp)))throw new Error(`素材 ${mid} 请选择有效的北京时间，或留空立即发布。`);schedules[mid]=local?new Date(stamp).toISOString():null;}
    return {idempotency_key:operation,source:"manual",material_ids:[...selected.keys()],account_ids:candidateIds,pairs:rows,material_schedules:schedules,processing_mode:processing};
  }
  function renderAccounts(){
    const activeCount=P.accounts.filter(a=>a.status==="active").length;$("xpContent").innerHTML=`<section class="xp-summary"><article><span class="xp-muted">我的 X 账号</span><strong>${P.accounts.length}</strong></article><article><span class="xp-muted">授权有效</span><strong>${activeCount}</strong></article><article><span class="xp-muted">允许发布</span><strong>${P.accounts.filter(a=>a.publish_approved).length}</strong></article><article><span class="xp-muted">需要处理</span><strong>${P.accounts.length-activeCount}</strong></article></section><section class="xp-panel"><div class="xp-section-head"><div><h2>我的授权账号</h2><p>沿用 X 账号列表；仅管理当前登录用户拥有的账号。</p></div><div class="xp-actions"><a href="/x-accounts.html" class="xp-button">账号授权</a><button id="xpOpenExcel" class="xp-button primary">Excel 发布</button><button id="xpReloadOwn" class="xp-button">刷新列表</button></div></div><div class="xp-filters"><input id="xpOwnSearch" class="xp-input" type="search" placeholder="搜索名称、@账号或 X ID" aria-label="搜索我的账号"><span id="xpOwnCount" class="xp-muted"></span></div><div class="xp-table-wrap"><table class="xp-table xp-account-table"><thead><tr><th>X账号</th><th>运营统计</th><th>自动发布 Post</th><th>剧语言</th><th>允许发布</th><th>公众数据</th><th>后台状态</th><th>操作</th></tr></thead><tbody id="xpOwnRows"></tbody></table></div></section>`;
    const paint=()=>{const q=$("xpOwnSearch").value.toLowerCase(),rows=P.accounts.filter(a=>[a.display_name,a.username,a.x_user_id].some(x=>String(x || "").toLowerCase().includes(q)));$("xpOwnCount").textContent=`显示 ${rows.length} / ${P.accounts.length} 个账号`;$("xpOwnRows").innerHTML=rows.map(a=>{const s=a.operating_stats || {},m=a.public_metrics || {};return `<tr><td><div class="xp-account-cell">${avatar(a)}<div><strong>${e(a.display_name || a.username)}</strong><small>@${e(a.username)} · ID ${e(a.x_user_id)}</small></div></div></td><td><div class="xp-metrics">${[["累计 Post",s.published_posts_total],["昨日 Post",s.published_posts_yesterday],["累计 Repost",s.reposts_total],["昨日 Repost",s.reposts_yesterday],["累计收入",s.revenue_total_usd],["昨日收入",s.revenue_yesterday_usd]].map(([k,v])=>`<span>${k}<b>${e(v ?? "—")}</b></span>`).join("")}</div></td><td><span class="xp-tag">${a.daily_auto_publish_configured?"已配置":"未配置"}</span></td><td>${e(label(a.language))}<p class="xp-muted">由账号剧语言设置决定</p></td><td>${a.publish_approved?"已允许":"未允许"}</td><td>粉丝 ${e(m.followers_count ?? "—")}<br>帖子 ${e(m.tweet_count ?? "—")}<br>喜欢 ${e(m.like_count ?? "—")}</td><td><span class="xp-tag">${e(P.status(a.status))}</span><p class="xp-muted">${e(P.reason(a))}</p></td><td><div class="xp-actions"><button class="xp-button small" data-own-settings="${e(a.account_id)}">发布设置</button><button class="xp-button small" data-own-pool="${e(a.account_id)}">素材池</button></div></td></tr>`;}).join("") || '<tr><td colspan="8" class="xp-empty">没有符合条件的账号</td></tr>';};
    paint();$("xpOwnSearch").oninput=paint;$("xpReloadOwn").onclick=event=>P.busy(event.target,async()=>{try{await P.refreshAccounts();paint();}catch(error){P.error("xpPageError",error);}});$("xpOwnRows").onclick=event=>{const s=event.target.closest("[data-own-settings]"),p=event.target.closest("[data-own-pool]");if(s)P.openSettings(s.dataset.ownSettings,paint).catch(error=>P.error("xpPageError",error));if(p)P.openPool(p.dataset.ownPool).catch(error=>P.error("xpPageError",error));};$("xpOpenExcel").onclick=()=>P.openExcel().catch(error=>P.error("xpPageError",error));
  }
  function stopButton(batch){
    const count=Number(batch.stoppable_count);
    if(batch.source!=="manual" || !(count>0))return "";
    return `<button type="button" class="xp-button small xp-stop" data-stop-batch="${e(batch.batch_id)}" data-count="${count}" aria-label="手动终止批次 ${e(batch.batch_id)}，可终止 ${count} 条">手动终止</button>`;
  }
  function confirmStop(button,onStopped){
    if($("xpStopDialog"))return;
    const id=button.dataset.stopBatch,count=Number(button.dataset.count);
    const modal=P.dialog("xpStopDialog",`终止批次 ${id}？`,
      `<p>当前有 <strong>${count} 条</strong>任务可终止。确认后，只会终止该批次中尚未开始向 X 上传的任务。</p>
       <p>已发布的帖子会保留，正在上传或发帖的任务会继续，结果待核对的任务仍需核对。</p>
       <p class="xp-muted">终止后无法恢复原任务。实际终止数量以确认时的状态为准。</p>
       <div id="xpStopError" class="xp-error" role="alert" hidden></div>`,
      '<button class="xp-button" data-xp-close autofocus>取消</button><button class="xp-button xp-stop-confirm" id="xpConfirmStop">确认终止</button>');
    const confirm=modal.querySelector("#xpConfirmStop");
    modal.oncancel=event=>{if(confirm.disabled)event.preventDefault();};
    confirm.onclick=async()=>{
      if(confirm.disabled)return;
      const buttons=modal.querySelectorAll("button");
      buttons.forEach(node=>node.disabled=true);
      confirm.textContent="正在终止…";
      let result;
      try{
        result=await P.post("/batches/"+encodeURIComponent(id)+"/stop",{});
        if(result.batch?.batch_id!==id || !Number.isInteger(result.stopped_count))throw new Error("未收到完整的终止结果");
      }catch(error){
        P.error("xpStopError",error.message+"。请关闭后刷新记录，核对最新状态。");
        buttons.forEach(node=>node.disabled=false);
        confirm.hidden=true;
        modal.querySelector("footer [data-xp-close]").textContent="关闭";
        return;
      }
      modal.close();
      const message=result.stopped_count ? `批次 ${id} 已终止 ${result.stopped_count} 条任务` : `批次 ${id} 已无可终止的任务`;
      P.toast(message);
      onStopped(result.batch,message);
    };
  }
  async function records(batchId){
    const version=++generation;
    const valid=()=>version===generation&&current==="records";
    $("xpContent").innerHTML='<section class="xp-panel"><div class="xp-section-head"><div><h2>发布记录</h2><p>包含手动、素材池与 Excel；上一批进行中也可创建下一批。</p></div><button id="xpCreateNext" class="xp-button primary">继续创建下一批</button></div><div id="xpRecordsError" class="xp-error" hidden></div><div class="xp-table-wrap"><table class="xp-table"><thead><tr><th>批次</th><th>来源</th><th>状态</th><th>帖子数</th><th>创建时间（北京时间）</th><th>操作</th></tr></thead><tbody id="xpRecordRows"><tr><td colspan="6" class="xp-empty">正在加载…</td></tr></tbody></table></div><div class="xp-actions"><button id="xpRecordPrev" class="xp-button small">上一页</button><button id="xpRecordNext" class="xp-button small">下一页</button><button id="xpRecordRefresh" class="xp-button small">刷新</button></div></section>';
    $("xpCreateNext").onclick=()=>navigate("manual");
    let request=0;
    const load=async()=>{
      if(!valid())return;
      const seq=++request;
      P.error("xpRecordsError","");
      try{
        const data=await P.api("/batches?"+new URLSearchParams({cursor:recordCursor,limit:"50"}));
        if(!valid()||seq!==request)return;
        recordNext=data.next_cursor || "";
        $("xpRecordRows").innerHTML=(data.items || []).map(b=>{
          const stopped=b.terminated_count ? `<span class="xp-muted xp-stop-count">已终止 ${Number(b.terminated_count)} 条</span>` : "";
          return `<tr><td>${e(b.batch_id)}</td><td>${e({manual:"手动",pool:"素材池",excel:"Excel"}[b.source] || b.source)}</td>
            <td>${b.status==="terminated"&&stopped ? "已终止 "+Number(b.terminated_count)+" 条" : e(P.status(b.status))+stopped}</td>
            <td>${Number(b.total_tasks || 0)}</td><td>${e(P.bj(b.created_at_utc))}</td>
            <td><div class="xp-actions"><button class="xp-button small" data-batch="${e(b.batch_id)}">查看详情</button>${stopButton(b)}</div></td></tr>`;
        }).join("") || '<tr><td colspan="6" class="xp-empty">暂无发布批次</td></tr>';
        $("xpRecordPrev").disabled=!recordStack.length;
        $("xpRecordNext").disabled=!recordNext;
      }catch(error){if(valid()&&seq===request)P.error("xpRecordsError",error);}
    };
    $("xpRecordPrev").onclick=()=>{recordCursor=recordStack.pop() || "";load();};
    $("xpRecordNext").onclick=()=>{recordStack.push(recordCursor);recordCursor=recordNext;load();};
    $("xpRecordRefresh").onclick=load;
    $("xpRecordRows").onclick=event=>{
      const stop=event.target.closest("[data-stop-batch]");
      if(stop){confirmStop(stop,load);return;}
      const b=event.target.closest("[data-batch]");
      if(b)detail(b.dataset.batch,load);
    };
    await load();
    if(batchId&&valid())await detail(batchId,load);
  }
  async function detail(id,refreshList){
    if(current!=="records")return;
    const version=generation;
    const modal=P.dialog("xpBatchDetail","批次 "+id+" · 发布详情",
      '<div id="xpDetailError" class="xp-error" role="alert" hidden></div><div id="xpDetailContent" aria-live="polite"></div>',
      '<button id="xpDetailRefresh" class="xp-button">刷新详情</button><button class="xp-button primary" data-xp-close>关闭</button>');
    modal.classList.add("xp-detail-drawer");
    document.documentElement.classList.add("xp-detail-open");
    const body=modal.querySelector(".xp-dialog-body"),content=modal.querySelector("#xpDetailContent"),refresh=modal.querySelector("#xpDetailRefresh");
    const valid=()=>modal.isConnected&&modal.open&&version===generation&&current==="records";
    modal.addEventListener("close",()=>{
      if(!document.querySelector(".xp-detail-drawer[open]"))document.documentElement.classList.remove("xp-detail-open");
    },{once:true});
    modal.addEventListener("click",event=>{
      if(event.target!==modal)return;
      const rect=modal.getBoundingClientRect();
      if(event.clientX<rect.left||event.clientX>rect.right||event.clientY<rect.top||event.clientY>rect.bottom)modal.close();
    });
    const render=(batch,message="")=>{
      const summary=batch.blocked_reason || message;
      content.innerHTML=`<div class="xp-detail-summary"><strong>批次 ${e(batch.batch_id)}</strong><span class="xp-tag">${e(P.status(batch.status))}</span>${stopButton(batch)}</div>${summary?`<div class="xp-notice" role="status">${e(summary)}</div>`:""}${P.taskRows(batch.items) || '<div class="xp-empty">任务准备中</div>'}`;
    };
    content.onclick=event=>{
      const stop=event.target.closest("[data-stop-batch]");
      if(!stop||refresh.disabled)return;
      confirmStop(stop,(batch,message)=>{
        if(valid()){P.error("xpDetailError","");render(batch,message);}
        refreshList();
      });
    };
    const load=async()=>{
      if(!valid()||refresh.disabled)return;
      refresh.disabled=true;
      const stop=content.querySelector("[data-stop-batch]");
      if(stop)stop.disabled=true;
      P.error("xpDetailError","");
      const scrollTop=body.scrollTop;
      content.setAttribute("aria-busy","true");
      if(!content.innerHTML)content.innerHTML='<div class="xp-empty">正在加载详情…</div>';
      try{
        const data=await P.api("/batches/"+encodeURIComponent(id));
        if(!valid())return;
        const batch=data.batch;
        if(!batch)throw new Error("批次详情不完整，请刷新重试。");
        render(batch);
        body.scrollTop=scrollTop;
      }catch(error){
        if(!valid())return;
        P.error("xpDetailError",error);
        if(content.querySelector(".xp-empty"))content.innerHTML='<div class="xp-empty">详情加载失败，请点击下方“刷新详情”重试。</div>';
      }finally{
        if(valid()){if(stop)stop.disabled=false;refresh.disabled=false;content.removeAttribute("aria-busy");}
      }
    };
    refresh.onclick=load;
    await load();
  }
  async function navigate(view,batchId){$("xpBatchDetail")?.close();current=["accounts","manual","records"].includes(view)?view:"manual";P.error("xpPageError","");document.querySelectorAll("#xpMainTabs [data-view]").forEach(a=>a.classList.toggle("active",a.dataset.view===current));Promise.resolve(QuickNav.render({container:"#quickNav",auth:P.auth,activeKey:current==="records"?"xVideoPublishRecords":"xVideoPublish"})).catch(()=>{});history.replaceState(null,"",`?view=${current}${batchId?"&batch="+encodeURIComponent(batchId):""}`);if(current==="manual")renderManual();else if(current==="accounts")renderAccounts();else await records(batchId);}
  async function boot(){
    $("xpShowNav").onclick=()=>$("xpSidebar").classList.add("open");$("xpHideNav").onclick=()=>$("xpSidebar").classList.remove("open");
    try{P.auth=await P.api("/api/ui/topbar");Promise.resolve(QuickNav.render({container:"#quickNav",auth:P.auth,activeKey:"xVideoPublish"})).catch(()=>{});UiTopbar.render({auth:P.auth,userCard:"#userCard",authButton:"#authButton",refreshButton:"#refreshPage"});$("authButton").onclick=()=>UiTopbar.handleAuthAction({auth:P.auth,api:P.api});if(!P.allowed(P.auth)){$("xpGate").textContent=P.auth.authenticated?"当前账号没有 X 平台推广权限，请联系管理员分配。":"请先登录 AI 自动后台。";return;}const [languageResult,draftResult]=await Promise.all([P.api("/languages"),P.api("/draft"),P.refreshAccounts()]);languages=languageResult.items || [];restore(draftResult.draft);$("xpGate").hidden=true;$("xpContent").hidden=false;$("xpMainTabs").onclick=event=>{const a=event.target.closest("[data-view]");if(a){event.preventDefault();navigate(a.dataset.view).catch(error=>P.error("xpPageError",error));}};const query=new URLSearchParams(location.search);await navigate(query.get("view") || "manual",query.get("batch"));if(P.pending("batch"))P.showPending(accepted);}catch(error){$("xpGate").textContent="加载失败，请刷新重试；已保存草稿保持不变。";P.error("xpPageError",error);}
  }
  window.addEventListener("beforeunload",event=>{if(dirty){event.preventDefault();event.returnValue="";}});boot();
})();
