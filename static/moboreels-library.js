(function (root) {
  "use strict";
  const API = "/api/moboreels";
  const LANGUAGES = {2:"繁体中文",3:"英语",4:"西班牙语",5:"葡萄牙语",6:"法语",7:"俄语",8:"意大利语",9:"日语",10:"阿拉伯语",11:"印尼语",12:"泰语",13:"越南语",14:"韩语",15:"菲律宾语",16:"德语",17:"印地语",18:"孟加拉语",21:"马来西亚语",22:"土耳其语"};
  const ACTIVE_RUN = new Set(["queued", "running"]);
  const ACTIVE_PROMOTION = new Set(["creating", "pending", "sending"]);
  const GOOD_PROMOTION = new Set(["succeeded", "success"]);
  function escapeHtml(value) { return String(value == null ? "" : value).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
  function safeUrl(value) {
    try { const url = new URL(String(value || "")); return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password ? url.href : ""; } catch (_) { return ""; }
  }
  function coverUrl(value) {
    const original = safeUrl(value);
    if (!original) return "";
    const url = new URL(original);
    if (url.host === "video-cdn3.cdreader.com" && !original.split("#")[0].includes("?")) {
      url.search = "imageMogr2/thumbnail/120x168/format/webp/quality/80";
    }
    return url.href;
  }
  function bindCoverImage(image) {
    const wrap = image.parentElement;
    image.addEventListener("load", () => wrap.classList.add("is-loaded"), {once:true});
    image.addEventListener("error", () => {
      const original = image.dataset.originalSrc;
      if (original) { delete image.dataset.originalSrc; image.src = original; return; }
      image.remove();
      wrap.querySelector(".cover-state").textContent = "封面不可用";
    });
    if (image.complete && image.naturalWidth > 0) wrap.classList.add("is-loaded");
  }
  function updatePromotionButtons(container, row) {
    container.querySelectorAll('[data-action="promotion"]').forEach(button => {
      if (button.dataset.storyId === String(row.story_id)) button.textContent = promotionButton(row);
    });
  }
  // Share identical reads and cancel an obsolete query without caching personal data.
  function createReadLoader(api) {
    let active = null;
    return {
      load(url) {
        if (active && active.url === url) return active.promise;
        if (active) active.controller.abort();
        const request = {url, controller:new root.AbortController()};
        request.promise = api(url, {signal:request.controller.signal}).finally(() => {
          if (active === request) active = null;
        });
        active = request;
        return request.promise;
      },
      cancel() { if (active) { active.controller.abort(); active = null; } }
    };
  }
  function settled(promise) { return promise.then(data => ({data}), error => ({error})); }
  function outcome(result) { if (result.error) throw result.error; return result.data; }
  function text(value) { return value == null || value === "" || value === "-" ? "—" : String(value); }
  function number(value) { const n = Number(value); return Number.isFinite(n) && n >= 0 ? n : 0; }
  function count(value) { return number(value).toLocaleString("zh-CN"); }
  function language(id) { return LANGUAGES[Number(id)] || (Number(id) === -1 ? "未提供语言" : `未知语言（${text(id)}）`); }
  function fee(value) { return Number(value) > 0 ? `第 ${Number(value)} 集` : "未提供"; }
  function formatUTC(value) {
    if (value == null || value === "") return "—";
    let dateValue = value;
    if (typeof value === "number") dateValue = value < 1000000000000 ? value * 1000 : value;
    else if (/^\d{4}-\d\d-\d\d[ T]\d\d:\d\d/.test(value) && !/(Z|[+-]\d\d:\d\d)$/i.test(value)) dateValue = value.replace(" ", "T") + "Z";
    const date = new Date(dateValue);
    if (Number.isNaN(date.getTime())) return "—";
    return new Intl.DateTimeFormat("zh-CN", { timeZone:"Asia/Shanghai", year:"numeric", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", second:"2-digit", hour12:false }).format(date);
  }
  function promotionButton(row) {
    const status = row.promotion_status || (row.promotion && row.promotion.status) || "";
    if (GOOD_PROMOTION.has(status)) return "查看推广链接";
    if (ACTIVE_PROMOTION.has(status)) return "查看生成进度";
    if (status === "unknown") return "结果待核对";
    if (status === "rejected") return "重新生成";
    return Number(row.is_show) === 1 ? "生成推广链接" : "查看历史链接";
  }
  function runModel(run) {
    if (!run) return {label:"暂无同步记录", kind:"", active:false, progress:0, detail:""};
    const active = ACTIVE_RUN.has(run.status);
    const stage = {fetching:"正在获取剧目",writing:"正在更新剧库",verifying:"正在核对数据"}[run.stage] || "正在准备同步";
    const pages = number(run.total_pages), fetched = number(run.fetched_pages);
    const rows = number(run.total_rows), processed = number(run.processed_rows), compared = number(run.compared_rows);
    let progress = 0, detail = "";
    if (run.stage === "fetching") { progress = pages ? Math.min(50, fetched / pages * 50) : 0; detail = `已读取 ${count(fetched)}${pages ? ` / ${count(pages)}` : ""} 页`; }
    else if (run.stage === "writing") { progress = 50 + (rows ? Math.min(45, processed / rows * 45) : 0); detail = processed === 0 && compared > 0 ? `已读取 ${count(compared)} 条已有剧目，正在比对资料` : `已处理 ${count(processed)} / ${count(rows)} 条剧目`; }
    else if (run.stage === "verifying") { const verified = number(run.verified); progress = 95 + (rows ? Math.min(4, verified / rows * 4) : 0); detail = `已核对 ${count(verified)} / ${count(rows)} 条剧目`; }
    if (run.status === "succeeded") return {label:"同步完成",kind:"success",active:false,progress:100,detail:`本次核对 ${count(rows)} 条剧目`};
    if (run.status === "failed") return {label:"同步未完成",kind:"error",active:false,progress,detail};
    return {label:run.status === "queued" ? "等待开始" : stage,kind:"running",active,progress,detail};
  }
  const MATERIAL_RUNNING = new Set(["queued","listing","running"]);
  const MATERIAL_RATIOS = {all:"全部", "9:16":"9:16", "4:5":"4:5", other:"其他"};
  function materialModel(run) {
    const total=number(run.total), ready=number(run.ready), skipped=number(run.skipped);
    const failed=number(run.failed), checking=number(run.checking), queued=number(run.queued);
    const waiting=number(run.waiting), retry=Math.ceil(number(run.retry_after));
    const working=MATERIAL_RUNNING.has(run.status);
    const active=(run.active||[]).filter(file=>file.stage!=="waiting");
    const paused=working && !active.length && (waiting>0 || retry>0);
    const label=paused ? "等待重试" : {
      queued:"排队中", listing:"正在获取素材", running:queued&&!active.length?"排队中":"处理中", completed:"已全部入库",
      partial:"部分失败", failed:"任务失败", empty:"暂无素材", unavailable:"暂不可下载", checking:"等待核对"
    }[run.status] || "状态待确认";
    const kind=paused?"warning":working?"running":run.status==="completed"?"success":
      ["partial","failed"].includes(run.status)?"error":checking?"warning":"";
    const scope=Object.hasOwn(MATERIAL_RATIOS,run.ratio)?MATERIAL_RATIOS[run.ratio]:"全部";
    return {total,ready,skipped,failed,checking,working,queued,waiting,retry,active,scope,label,kind,done:ready+skipped};
  }
  function materialStatus(run) {
    if (!run) return "";
    const m=materialModel(run);
    const result=m.total ? ` · ${count(m.done)}/${count(m.total)}` : "";
    return `<span class="badge ${m.kind}">${m.scope} · ${escapeHtml(m.label)}${result} ›</span>`;
  }
  function materialBytes(bytes) {
    const n=number(bytes);
    return n>=1e9 ? (n/1e9).toFixed(2)+" GB" : n>=1e6 ? (n/1e6).toFixed(1)+" MB" : count(Math.round(n/1000))+" KB";
  }
  function materialTransfer(file) {
    const stage={downloading:"下载中",uploading:"上传中",checking:"核对中",submitting:"入库中",waiting:"等待重试",
      verifying:"校验中",copying:"上传中",queued:"等待下载",resolving:"获取地址中"}[file.stage] || "处理中";
    const total=number(file.total_bytes), received=number(file.received);
    const size=total ? `${materialBytes(received)} / ${materialBytes(total)}` : received ? materialBytes(received) : "";
    const name=escapeHtml(text(file.name));
    return `<div class="material-transfer"><div><span class="material-name" title="${name}">${name}</span>
      <span>${stage} ${size}</span></div>${total ? `<progress aria-label="文件传输进度" max="${total}" value="${received}"></progress>` : ""}</div>`;
  }
  function materialSummary(run) {
    const m=materialModel(run);
    const totals=[["新入库",m.ready],["已存在",m.skipped],["失败",m.failed],["待核对",m.checking]];
    const queue=[];
    if(m.queued)queue.push(`<span>排队中 ${count(m.queued)} 条</span>`);
    if(m.waiting)queue.push(`<span>等待重试 ${count(m.waiting)} 条</span>`);
    const reason=String(run.error||"").replace(/^\d+ 条素材等待重试。/,"");
    const waitNote=m.working && (m.waiting || m.retry || reason)
      ? `<div class="material-wait">${reason ? `<p>${escapeHtml(reason)}</p>` : ""}
        <p>${m.retry ? `约 ${count(m.retry)} 秒后自动重试。` : "后台会自动继续，无需重新提交。"}</p></div>` : "";
    return `<div class="material-progress"><span class="badge ${m.kind}">${escapeHtml(m.label)}</span>
      <span class="material-scope">${m.working || run.status==="checking" ? "本批" : "上次"} · ${m.scope==="全部" || m.scope==="其他" ? m.scope+"画幅" : m.scope}</span>
      ${m.total ? `<span>已入库 <strong>${count(m.done)}</strong> / ${count(m.total)} 条</span>` : ""}</div>
      ${m.total ? `<progress aria-label="素材入库进度" max="${m.total}" value="${m.done}"></progress>
      <div class="material-counts">${totals.map(([title,n])=>`<div>${title}<strong>${count(n)}</strong></div>`).join("")}</div>` : ""}
      ${queue.length ? `<div class="material-queue">${queue.join("")}</div>` : ""}
      ${waitNote}${m.active.map(materialTransfer).join("")}`;
  }
  function materialIssues(run) {
    const issues=(run.items||[]).filter(item=>["failed","checking"].includes(item.state));
    if(!issues.length)return "";
    return `<h3>需关注的素材</h3>`+issues.map(item=>{
      const failed=item.state==="failed";
      return `<div class="material-issue"><span class="badge ${failed?"error":"warning"}">${failed?"失败":"待核对"}</span>
        <div>${escapeHtml(text(item.name))}<p>${escapeHtml(item.error || (failed?"本条未能入库":"正在核对原入库回执"))}</p></div></div>`;
    }).join("");
  }
  function renderRow(row, index=0) {
    const id = escapeHtml(row.story_id), original = safeUrl(row.img_src), image = coverUrl(original), shown = Number(row.is_show) === 1;
    const cover = image ? `<span class="cover-state" aria-hidden="true">加载中</span><img src="${escapeHtml(image)}"${image !== original ? ` data-original-src="${escapeHtml(original)}"` : ""} alt="${escapeHtml(text(row.story_name))}封面" loading="${index < 8 ? "eager" : "lazy"}" width="43" height="60" decoding="async" referrerpolicy="no-referrer">` : "暂无封面";
    return `<tr><td><div class="drama-cell"><div class="cover-wrap">${cover}</div><div><a class="drama-name" href="#" data-action="detail" data-story-id="${id}">${escapeHtml(text(row.story_name))}</a><span class="story-id">ID ${id}</span></div></div></td><td class="nowrap">${escapeHtml(language(row.lang_id))}</td><td>${escapeHtml(text(row.local_type_text || {1:"本土剧",2:"译制剧",4:"动态漫"}[row.local_type]))}<span class="cell-sub">${escapeHtml(text(row.audio_type_text || {1:"原声剧",2:"配音剧"}[row.audio_type]))}</span></td><td class="nowrap">${escapeHtml(fee(row.payepisfrom))}</td><td><span class="badge ${shown ? "success" : ""}">${shown ? "上架" : "下架 / 隐藏"}</span></td><td class="nowrap">${escapeHtml(text(row.source_publish_time || row.publish_time))}</td><td><div class="row-actions"><button class="btn mini" type="button" data-action="detail" data-story-id="${id}">详情</button><button class="btn mini" type="button" data-action="episodes" data-story-id="${id}">获取剧集地址</button><button class="btn mini material-download" type="button" data-action="materials" data-story-id="${id}" title="选择当前语种的投放素材画幅，自动入库到社媒moboreel">素材下载</button><button class="btn mini ${shown ? "btn-primary" : ""}" type="button" data-action="promotion" data-story-id="${id}">${promotionButton(row)}</button></div><button type="button" class="material-status" data-action="material-status" data-story-id="${id}" title="查看素材下载详情">${materialStatus(row.material_run)}</button></td></tr>`;
  }
  function field(label, value) { return `<div class="detail-field"><span>${escapeHtml(label)}</span>${escapeHtml(text(value))}</div>`; }
  function detailHtml(row) {
    const netdisk = row.baidu_link || row.baiduLink || "", diskCode = row.baidu_link_code || row.baiduLinkCode || "";
    return `<div class="detail-grid">${field("剧目 ID",row.story_id)}${field("语言",language(row.lang_id))}${field("状态",Number(row.is_show) === 1 ? "上架" : "下架 / 隐藏")}${field("分类",row.c_name)}${field("频道",row.channel_text)}${field("短剧类型",row.local_type_text)}${field("音轨类型",row.audio_type_text)}${field("版权类型",row.holder_text)}${field("收费起始集",fee(row.payepisfrom))}${field("完结状态",row.is_full_text)}${field("来源上架时间",row.source_publish_time || row.publish_time)}${field("最近同步（北京时间）",formatUTC(row.last_seen_at))}</div><section class="detail-section"><h3>剧情简介</h3><p class="description">${escapeHtml(text(row.introduce))}</p></section><section class="detail-section"><h3>网盘资料</h3><div class="share-info">${escapeHtml(text(netdisk))}</div>${diskCode && diskCode !== "-" ? `<p class="muted">提取码：${escapeHtml(diskCode)}</p>` : ""}${netdisk && netdisk !== "-" ? `<button class="btn mini" data-copy="netdisk" type="button">复制网盘资料</button>` : ""}</section><div class="detail-footer"><button class="btn btn-primary" type="button" data-action="promotion" data-story-id="${escapeHtml(row.story_id)}">${promotionButton(row)}</button><span class="muted">推广链接归属于当前登录用户。</span></div>`;
  }
  function linkCard(label, value, key, isCode) {
    const safe = isCode ? String(value || "") : safeUrl(value);
    return `<div class="link-card"><div class="link-card-head"><span>${label}</span>${safe ? `<button class="btn mini" data-copy="${key}" type="button">复制</button>` : ""}</div>${isCode ? `<span class="link-value code-value">${escapeHtml(text(safe))}</span>` : safe ? `<a class="link-value" href="${escapeHtml(safe)}" target="_blank" rel="noopener noreferrer">${escapeHtml(safe)}</a>` : `<span class="link-value">未提供有效链接</span>`}</div>`;
  }
  function channelLinkForm(promotion) {
    const choices = [[promotion.deep_link, "story", "剧目"], [promotion.home_link, "home", "主页"]]
      .filter(([url]) => safeUrl(url))
      .map(([, value, label]) => `<option value="${value}">${label}</option>`).join("");
    if (!choices) return "";
    return `<form class="link-card channel-link-form" data-channel-link>
      <h3>渠道统计短链</h3>
      <p class="muted">把生成的短链放入视频说明或评论，点击会归到所选渠道和当前发布人。</p>
      <div class="channel-link-controls">
        <label>发布渠道<select name="platform" required><option value="">请选择</option><option value="youtube">YouTube</option><option value="x">X</option><option value="fb">Facebook</option><option value="tt">TikTok</option></select></label>
        <label>跳转到<select name="destination">${choices}</select></label>
        <button class="btn btn-primary" type="submit">生成统计短链</button>
      </div>
      <p class="muted" role="status" data-link-status></p>
      <div class="channel-link-result" hidden><input id="channelShortValue" aria-label="渠道统计短链" readonly>
        <button class="btn mini" type="button" data-copy="channel_link">复制短链</button></div>
    </form>`;
  }
  function promotionHtml(promotion, row, currentName) {
    const attribution = `<p class="promotion-intro">推广归属：${escapeHtml(text((promotion && promotion.star_name) || currentName))}<br>同一用户对同一部短剧复用已有推广链接。</p>`;
    if (!promotion) return attribution + `<div class="notice">${Number(row.is_show) === 1 ? "尚未生成推广链接。" : "该剧已下架，暂不能生成新链接；当前用户没有已保存的历史链接。"}</div>`;
    if (GOOD_PROMOTION.has(promotion.status)) return attribution + channelLinkForm(promotion)
      + linkCard("推广口令", promotion.koc_code, "koc_code", true)
      + '<details><summary>供应商原链（直接访问不计入后台点击）</summary>'
      + linkCard("剧目推广链接", promotion.deep_link, "deep_link", false)
      + linkCard("主页链接", promotion.home_link, "home_link", false) + '</details>'
      + `<p class="promotion-result-note">生成时间（北京时间）：${escapeHtml(formatUTC(promotion.created_at))}${Number(row.is_show) !== 1 ? "<br>该剧目前已下架，以上为历史生成结果。" : ""}</p>`;
    if (ACTIVE_PROMOTION.has(promotion.status)) return attribution + '<div class="notice">推广链接正在生成，页面会自动更新结果，请勿重复提交。</div>';
    if (promotion.status === "unknown") {
      const reason = escapeHtml(promotion.message || "本次建链结果待核对。");
      const reference = promotion.request_id ? linkCard("供应方请求号", promotion.request_id, "request_id", true) : "";
      return attribution + `<div class="notice">${reason}</div>` + reference + '<p class="muted">请管理员向 Moboreels 核对这笔请求。已生成的链接可以补回，确认未创建后可以重试。</p>';
    }
    if (promotion.status === "rejected") return attribution + `<div class="notice error">${escapeHtml(promotion.message || promotion.error_message || "本次请求未成功，可稍后重试。")}</div>${Number(row.is_show) === 1 ? '<button class="btn btn-primary" type="button" data-action="retry-promotion">重试生成</button>' : ""}`;
    return attribution + '<div class="notice">推广结果暂不可用，请刷新查看或联系管理员核对。</div>';
  }
  function createPromotionLoader(api) {
    const inFlight = new Map();
    return function load(row, retry) {
      const key = String(row.story_id);
      if (inFlight.has(key)) return inFlight.get(key);
      const path = `${API}/dramas/${encodeURIComponent(key)}/promotion`;
      const promise = (async () => {
        const existing = await api(path);
        if (!retry && existing.promotion) return existing;
        if (retry && existing.promotion && existing.promotion.status !== "rejected") return existing;
        if (Number(row.is_show) !== 1) return existing;
        return api(path,{method:"POST",body:"{}"});
      })().finally(() => inFlight.delete(key));
      inFlight.set(key,promise);
      return promise;
    };
  }

  async function boot() {
    const doc = root.document, byId = id => doc.getElementById(id);
    const ids = ["quickNav","userCard","loginBtn","syncBtn","syncStatus","lastSuccess","syncUpdated","syncProgressWrap","syncProgress","syncProgressText","syncCounts","syncError","accessNotice","resultCount","refreshBtn","copyRecentStories","copyRecentResources","recentCopyStatus","recentCopyManual","filterForm","filterFields","searchInput","languageFilter","statusFilter","typeFilter","audioFilter","resetFiltersBtn","listError","dramaRows","pageSize","pageSummary","pageNumber","prevPage","nextPage","detailDialog","detailTitle","detailBody","promotionDialog","promotionTitle","promotionBody","materialDialog","materialContext","materialTitle","materialRatios","materialRatioNote","materialSummary","materialError","materialIssues","materialRecords","materialIds","materialHint","materialRefresh","materialStart","toast"];
    const el = Object.fromEntries(ids.map(id => [id,byId(id)]));
    const requestedStory = new URLSearchParams(root.location.search).get("story_id");
    if (requestedStory) { el.searchInput.value = requestedStory.slice(0,64); el.statusFilter.value = ""; }
    const state = {auth:{},allowed:false,accessDenied:false,pageActive:true,rows:[],total:0,page:1,size:50,listSequence:0,listBusy:false,sync:null,lastSuccess:null,syncTimer:null,syncPending:null,syncRevision:0,syncStarting:false,promotionTimer:null,promotionSequence:0,promotionRow:null,promotion:null,detail:null,detailSequence:0};
    let toastTimer, copyingRecent = false;
    function updateRecentButtons() {
      el.copyRecentStories.disabled = el.copyRecentResources.disabled = !state.allowed || copyingRecent;
    }
    function toast(message, isError) { el.toast.textContent=message;el.toast.classList.toggle("error",!!isError);el.toast.classList.add("show");clearTimeout(toastTimer);toastTimer=setTimeout(()=>el.toast.classList.remove("show"),isError?5000:2500); }
    function stopPolling() { clearTimeout(state.syncTimer);clearTimeout(state.promotionTimer);stopMaterialPolling(); }
    function permissionAllowed() { const user=state.auth.user;return !!(state.auth.authenticated && user && (user.is_admin || user.role==="admin" || (user.permissions && user.permissions.moboreels_library))); }
    function renderAuth() {
      if(root.UiTopbar)root.UiTopbar.render({auth:state.auth,userCard:el.userCard,authButton:el.loginBtn,loginText:"登录",logoutText:"退出登录"});
      else {el.userCard.textContent=state.auth.user?state.auth.user.name||"已登录":"未登录";el.loginBtn.textContent=state.auth.authenticated?"退出登录":"登录";}
      state.allowed=!state.accessDenied&&permissionAllowed();el.filterFields.disabled=!state.allowed;el.refreshBtn.disabled=!state.allowed||state.listBusy;el.syncBtn.disabled=!state.allowed||ACTIVE_RUN.has((state.sync||{}).status);el.pageSize.disabled=!state.allowed;
      updateRecentButtons();
      if (!state.allowed) {
        el.recentCopyStatus.textContent = "";
        el.recentCopyManual.value = "";
        el.recentCopyManual.hidden = true;
      }
      el.accessNotice.classList.toggle("hidden",state.allowed);
      if(!state.allowed){el.accessNotice.textContent=state.auth.authenticated?"当前账号没有 Moboreels 短剧库权限，请联系管理员在用户管理中分配。":"请先登录 AI 后台后使用 Moboreels 短剧库。";stopPolling();listReads.cancel();syncReads.cancel();state.listSequence++;state.promotionSequence++;state.detailSequence++;state.rows=[];state.promotion=null;state.detail=null;[el.detailDialog,el.promotionDialog,el.materialDialog].forEach(dialog=>{if(dialog.open)dialog.close();});el.detailBody.textContent="";el.promotionBody.textContent="";el.materialIds.textContent=el.materialSummary.textContent=el.materialIssues.textContent=el.materialError.textContent=el.materialContext.textContent=el.materialTitle.textContent="";el.dramaRows.innerHTML='<tr><td colspan="7" class="empty">登录并获得剧库权限后查看短剧。</td></tr>';el.resultCount.textContent="";el.prevPage.disabled=true;el.nextPage.disabled=true;}
    }
    async function api(url,options) {
      let response;
      try {response=await root.fetch(url,Object.assign({credentials:"same-origin",cache:"no-store",headers:{"Content-Type":"application/json"}},options||{}));}
      catch(cause){if(cause.name==="AbortError")throw cause;const error=new Error("网络连接暂时中断，请稍后刷新查看结果。");error.network=true;throw error;}
      const data=await response.json().catch(()=>({}));
      if(response.status===401){state.accessDenied=true;state.auth=data.auth||{authenticated:false};renderAuth();}
      if(response.status===403 && ["permission_denied","navigation_item_disabled","navigation_item_unavailable","navigation_item_permission_denied"].includes(data.error)){state.accessDenied=true;state.auth.user=Object.assign({},state.auth.user,{is_admin:false,role:"user",permissions:{}});renderAuth();}
      if(!response.ok){const messages={permission_denied:"当前账号没有此操作权限。",cookie_auth_required:"请重新登录后操作。",drama_not_found:"未找到该剧目，请刷新列表。",drama_unavailable:"该剧已下架，暂不能创建新的推广链接。",promotion_unknown:"请求结果待管理员核对，请勿重复创建。",moboreels_unavailable:"剧库服务暂不可用，请稍后再试。"};const error=new Error(response.status===401?"请先登录。":messages[data.error]||data.message||`请求未完成（${response.status}），请稍后查看结果。`);error.status=response.status;error.data=data;throw error;}
      return data;
    }
    const loadPromotion=createPromotionLoader(api);
    const listReads=createReadLoader(api), syncReads=createReadLoader(api);
    function bindImages(container){container.querySelectorAll("img").forEach(bindCoverImage);}
    function renderRows(){el.dramaRows.innerHTML=state.rows.length?state.rows.map(renderRow).join(""):'<tr><td colspan="7" class="empty">没有符合条件的短剧，试试调整筛选条件。</td></tr>';bindImages(el.dramaRows);const pages=Math.max(1,Math.ceil(state.total/state.size));el.resultCount.textContent=`共 ${count(state.total)} 条短剧`;el.pageNumber.textContent=`${state.page} / ${pages}`;el.pageSummary.textContent=state.total?`显示 ${(state.page-1)*state.size+1}–${Math.min(state.page*state.size,state.total)} 条`:"";el.prevPage.disabled=!state.allowed||state.listBusy||state.page<=1;el.nextPage.disabled=!state.allowed||state.listBusy||state.page>=pages;}
    function languageOptions(items){const selected=el.languageFilter.value;const values=new Map(Object.keys(LANGUAGES).map(id=>[Number(id),language(id)]));values.set(23,language(23));values.set(-1,language(-1));(items||[]).forEach(item=>{const id=typeof item==="object"?item.id:item;if(Number.isFinite(Number(id)))values.set(Number(id),language(id));});el.languageFilter.innerHTML='<option value="">全部语言</option>'+Array.from(values.entries()).sort((a,b)=>a[0]-b[0]).map(([id,label])=>`<option value="${id}">${escapeHtml(label)}</option>`).join("");el.languageFilter.value=selected;}
    function listUrl() {
      const params=new URLSearchParams({page_index:String(state.page),page_size:String(state.size),is_show:el.statusFilter.value});
      [["search",el.searchInput.value.trim()],["lang_id",el.languageFilter.value],["local_type",el.typeFilter.value],["audio_type",el.audioFilter.value]].forEach(([key,value])=>{if(value!=="")params.set(key,value);});
      return `${API}/dramas?${params}`;
    }
    async function fetchRows(initial) {
      if(!state.allowed)return;
      const sequence=++state.listSequence;
      state.listBusy=true;el.refreshBtn.disabled=true;el.prevPage.disabled=true;el.nextPage.disabled=true;el.listError.classList.add("hidden");el.resultCount.textContent="正在加载…";
      try {
        const data=initial?outcome(await initial):await listReads.load(listUrl());
        if(!state.allowed||sequence!==state.listSequence)return;
        state.total=number(data.total);state.rows=Array.isArray(data.list)?data.list:[];
        const max=Math.max(1,Math.ceil(state.total/state.size));
        if(state.page>max){state.page=max;state.listBusy=false;return fetchRows();}
        languageOptions(data.filters&&data.filters.languages);renderRows();watchMaterials();
      } catch(error) {
        if(error.name!=="AbortError"&&state.allowed&&sequence===state.listSequence){el.listError.textContent=error.message;el.listError.classList.remove("hidden");el.resultCount.textContent="列表加载失败";el.dramaRows.innerHTML='<tr><td colspan="7" class="empty">未能读取短剧列表，请点击“刷新列表”重试。</td></tr>';}
      } finally {
        if(sequence===state.listSequence){state.listBusy=false;el.refreshBtn.disabled=!state.allowed;el.prevPage.disabled=!state.allowed||state.page<=1;el.nextPage.disabled=!state.allowed||state.page>=Math.max(1,Math.ceil(state.total/state.size));}
      }
    }
    function renderSync(run,lastSuccess){state.sync=run;if(lastSuccess)state.lastSuccess=lastSuccess;if(run&&run.status==="succeeded"&&run.finished_at)state.lastSuccess=run.finished_at;const model=runModel(run);el.syncStatus.textContent=model.label;el.syncStatus.className=`badge ${model.kind}`;el.lastSuccess.textContent=`最近成功：${formatUTC(state.lastSuccess)}（北京时间）`;el.syncUpdated.textContent=run&&run.created_at?`本次开始：${formatUTC(run.created_at)}`:"";el.syncBtn.disabled=!state.allowed||model.active;el.syncBtn.textContent=model.active?"正在更新…":"立即更新";el.syncBtn.setAttribute("aria-busy",String(model.active));el.syncProgressWrap.classList.toggle("hidden",!run||(!model.active&&run.status!=="failed"));el.syncProgress.value=model.progress;el.syncProgressText.textContent=model.detail;el.syncCounts.innerHTML=run?[['新增',run.inserted],['资料更新',run.updated],['上架变化',run.listed],['下架变化',run.delisted]].map(([label,value])=>`<span>${label}<strong>${count(value)}</strong></span>`).join(""):"";const error=run&&run.status==="failed"?(run.message||run.error||"本次同步未完成，已提交的数据保留。请点击立即更新继续处理。"):"";el.syncError.textContent=error;el.syncError.classList.toggle("hidden",!error);}
    function scheduleSync(delay) {
      clearTimeout(state.syncTimer);
      if(state.pageActive&&state.allowed&&!state.syncStarting&&doc.visibilityState!=="hidden")state.syncTimer=setTimeout(pollSync,delay);
    }
    function pollSync(initial) {
      clearTimeout(state.syncTimer);
      if(!state.pageActive||!state.allowed||state.syncStarting||doc.visibilityState==="hidden")return Promise.resolve();
      if(state.syncPending)return state.syncPending;
      const previous=state.sync, revision=state.syncRevision;
      const pending=(async()=>{
        try {
          const data=initial?outcome(await initial):await syncReads.load(`${API}/sync-runs/latest`);
          if(!state.pageActive||!state.allowed||revision!==state.syncRevision||doc.visibilityState==="hidden")return;
          renderSync(data.run||null,data.last_success_at||(data.run&&data.run.last_success_at));
          if(previous&&ACTIVE_RUN.has(previous.status)&&data.run&&data.run.status==="succeeded")fetchRows();
        } catch(error) {
          if(error.name!=="AbortError"&&state.allowed&&revision===state.syncRevision){el.syncError.textContent=`同步状态暂时无法读取：${error.message}`;el.syncError.classList.remove("hidden");}
        } finally {
          if(state.syncPending===pending)state.syncPending=null;
          if(revision===state.syncRevision)scheduleSync(ACTIVE_RUN.has((state.sync||{}).status)?3000:30000);
        }
      })();
      state.syncPending=pending;
      return pending;
    }
    async function startSync() {
      if(!state.allowed||el.syncBtn.disabled)return;
      state.syncStarting=true;state.syncRevision++;clearTimeout(state.syncTimer);syncReads.cancel();
      el.syncBtn.disabled=true;el.syncBtn.textContent="正在启动…";
      try {
        const data=await api(`${API}/sync-runs`,{method:"POST",body:"{}"});
        if(!state.allowed)return;
        renderSync(data.run,data.last_success_at);
        toast(data.reused?"已有同步任务正在运行，已显示当前进度。":"已启动目录更新，可继续浏览剧库。");
      } catch(error) {
        if(state.allowed)toast(error.message,true);
      } finally {
        state.syncStarting=false;scheduleSync(500);
        if(state.allowed&&!ACTIVE_RUN.has((state.sync||{}).status)){el.syncBtn.disabled=false;el.syncBtn.textContent="立即更新";}
      }
    }

    // Opening a row never submits. Only the explicit start action can download a selected ratio.
    const materialRequests=new Set(), materialTimers=new Map();
    const materialChoices=Array.from(el.materialRatios.querySelectorAll("input"));
    let materialRow=null, canStartMaterial=false;
    function setMaterialScope(run, locked) {
      const counts=run?.ratio_counts;
      const scope=Object.hasOwn(MATERIAL_RATIOS,run?.ratio)?run.ratio:"all";
      let counted=false;
      for(const input of materialChoices) {
        if(locked)input.checked=input.value===scope;
        const n=counts?.[input.value], known=Number.isInteger(n) && n>=0;
        input.labels[0].querySelector("small").textContent=known?`${count(n)} 条`:"";
        counted=counted || known;
      }
      el.materialRatios.disabled=locked;
      el.materialRatioNote.textContent=(counted?"条数来自最近一次素材清单。":"")+
        (MATERIAL_RUNNING.has(run?.status)?"任务进行中，画幅已锁定。":!canStartMaterial?"":"开始时会重新检查素材，自动跳过已入库的视频。");
    }
    function stopMaterialPolling() {
      materialTimers.forEach(timer=>clearTimeout(timer));
      materialTimers.clear();
    }
    function materialVisible(id) {
      return el.materialDialog.open && materialRow && String(materialRow.story_id)===id;
    }
    function scheduleMaterial(row, immediate=false) {
      const id=String(row.story_id);
      clearTimeout(materialTimers.get(id));
      materialTimers.delete(id);
      if(!state.allowed || !state.pageActive || doc.visibilityState==="hidden" || materialRequests.has(id))return;
      const open=materialVisible(id), status=row.material_run?.status;
      if(!MATERIAL_RUNNING.has(status) && status!=="checking")return;
      if(!open && !state.rows.includes(row))return;
      const delay=open ? (status==="checking"?12000:3500) : 20000;
      materialTimers.set(id,setTimeout(()=>readMaterial(row,false),immediate?100:delay));
    }
    function watchMaterials(immediate=false) {
      stopMaterialPolling();
      state.rows.forEach(row=>scheduleMaterial(row,immediate));
      if(el.materialDialog.open && materialRow)scheduleMaterial(materialRow,immediate);
    }
    function showMaterial(row, error="") {
      const id=String(row.story_id);
      if(!materialVisible(id))return;
      const run=row.material_run, busy=materialRequests.has(id), working=MATERIAL_RUNNING.has(run?.status);
      el.materialSummary.innerHTML=run?materialSummary(run):busy?'<p class="muted">正在获取任务状态…</p>':"";
      setMaterialScope(run,working || !canStartMaterial);
      el.materialError.textContent=error || (!working && run?.error) || "";
      el.materialError.hidden=!el.materialError.textContent;
      el.materialIssues.innerHTML=run?materialIssues(run):"";
      const confirmed=(run?.items||[]).filter(x=>x.material_id && ["ready","skipped"].includes(x.state));
      el.materialRecords.hidden=!confirmed.length;
      el.materialIds.innerHTML=confirmed.map(x=>`<li><span>${escapeHtml(text(x.name))}</span><b>ID ${escapeHtml(x.material_id)}</b></li>`).join("");
      el.materialHint.textContent=working?"关闭窗口后，后台继续下载并自动入库。":
        run?.checking?"待核对的素材会继续查询原回执。":
        run?.updated_at?`更新于 ${formatUTC(run.updated_at)}`:run||error?"":"暂无下载记录。";
      el.materialRefresh.disabled=busy;
      el.materialStart.hidden=!canStartMaterial || working || busy || !!error;
      el.materialRefresh.hidden=!run && !error && canStartMaterial;
    }
    async function readMaterial(row, ratio) {
      const submit=!!ratio;
      const id=String(row.story_id);
      if(!state.allowed || materialRequests.has(id))return;
      clearTimeout(materialTimers.get(id));
      materialTimers.delete(id);
      materialRequests.add(id);
      if(materialVisible(id)) {
        el.materialRefresh.disabled=true;
        el.materialStart.disabled=true;
        if(submit){el.materialRatios.disabled=true;el.materialHint.textContent="正在提交下载任务…";}
      }
      let error="";
      try {
        const params=new URLSearchParams();
        if(row.lang_id)params.set("lang_id",row.lang_id);
        const path=`${API}/dramas/${encodeURIComponent(id)}/materials`;
        const latest=path+(params.toString()?"?"+params:"");
        if(submit)params.set("ratio",ratio);
        // Another operator may have started a different ratio while this chooser was open.
        const data=submit ? await api(`${path}/select?${params}`,{method:"POST",body:"{}"}).catch(cause=>{
          if(cause.status!==409 || cause.data?.error!=="ratio_conflict")throw cause;
          return api(latest);
        }) : await api(latest);
        if(!state.allowed)return;
        if(!Object.hasOwn(data,"run") || (submit && !data.run))throw new Error("尚未确认任务状态，请刷新进度。");
        if(data.run && (String(data.run.story_id)!==id || (data.run.lang_id && Number(data.run.lang_id)!==Number(row.lang_id)))) {
          throw new Error("任务归属与当前剧目或语种不符，请刷新列表。");
        }
        row.material_run=data.run;
        const current=state.rows.find(r=>String(r.story_id)===id);
        if(current)current.material_run=data.run;
        if(materialVisible(id))materialRow.material_run=data.run;
        el.dramaRows.querySelectorAll('[data-action="material-status"]').forEach(button=>{
          if(button.dataset.storyId===id)button.innerHTML=materialStatus(data.run);
        });
      } catch (cause) {
        if(!state.allowed)return;
        error=submit && (cause.network || cause.status>=500)?"提交结果待确认，请刷新进度查看任务。":cause.message;
        if(submit && !materialVisible(id))toast(error,true);
      } finally {
        materialRequests.delete(id);
        if(state.allowed) {
          if(materialVisible(id)) {
            el.materialStart.disabled=false;
            showMaterial(materialRow,error);
          }
          const current=state.rows.find(r=>String(r.story_id)===id);
          scheduleMaterial(materialVisible(id)?materialRow:current||row);
        }
      }
    }
    function openMaterial(row, canStart) {
      if(!state.allowed)return;
      materialRow=row;
      canStartMaterial=canStart;
      for(const input of materialChoices)input.checked=input.value==="all";
      setMaterialScope(row.material_run,!canStart || MATERIAL_RUNNING.has(row.material_run?.status));
      el.materialTitle.textContent=text(row.story_name);
      el.materialContext.textContent=`素材下载 · ${language(row.lang_id)} · ID ${row.story_id}`;
      el.materialDialog.showModal();
      el.materialSummary.textContent="";
      el.materialError.hidden=el.materialStart.hidden=el.materialRefresh.disabled=true;
      el.materialHint.textContent="正在获取任务状态…";
      el.materialIssues.textContent=el.materialIds.textContent="";
      el.materialRecords.open=false;
      el.materialRecords.hidden=true;
      if(row.material_run)showMaterial(row);
      readMaterial(row,false);
    }
    el.materialDialog.addEventListener("close",()=>{
      materialRow=null;
      watchMaterials();
    });
    el.materialRefresh.addEventListener("click",()=>{if(materialRow)readMaterial(materialRow,false);});
    el.materialStart.addEventListener("click",()=>{
      if(!materialRow || !canStartMaterial || el.materialStart.disabled || el.materialStart.hidden ||
        MATERIAL_RUNNING.has(materialRow.material_run?.status))return;
      const selected=materialChoices.find(input=>input.checked);
      if(selected && Object.hasOwn(MATERIAL_RATIOS,selected.value))readMaterial(materialRow,selected.value);
    });

    function updatePromotionRow(row,promotion) {
      row.promotion_status=promotion?promotion.status:"";
      const found=state.rows.find(item=>String(item.story_id)===String(row.story_id));
      if(found){found.promotion_status=row.promotion_status;updatePromotionButtons(el.dramaRows,found);}
      if(state.detail&&String(state.detail.story_id)===String(row.story_id)){state.detail.promotion_status=row.promotion_status;updatePromotionButtons(el.detailBody,state.detail);}
    }
    function showPromotion(promotion,row,sequence){if(!state.allowed||sequence!==state.promotionSequence||!el.promotionDialog.open)return;state.promotion=promotion;el.promotionBody.innerHTML=promotionHtml(promotion,row,state.auth.user&&state.auth.user.name);updatePromotionRow(row,promotion);clearTimeout(state.promotionTimer);if(state.pageActive&&doc.visibilityState!=="hidden"&&promotion&&ACTIVE_PROMOTION.has(promotion.status))state.promotionTimer=setTimeout(()=>pollPromotion(row,sequence),2000);}
    async function pollPromotion(row,sequence){if(sequence!==state.promotionSequence||!el.promotionDialog.open||!state.allowed||doc.visibilityState==="hidden")return;try{const data=await api(`${API}/dramas/${encodeURIComponent(String(row.story_id))}/promotion`);showPromotion(data.promotion||null,row,sequence);}catch(error){if(sequence===state.promotionSequence&&el.promotionDialog.open){el.promotionBody.innerHTML='<div class="notice">暂时无法读取生成结果，请关闭后重新查看；不会自动重复创建。</div>';}}}
    async function openPromotion(row,retry){if(!state.allowed)return;clearTimeout(state.promotionTimer);const sequence=++state.promotionSequence;state.promotionRow=row;state.promotion=null;el.promotionTitle.textContent=text(row.story_name);el.promotionBody.innerHTML='<p class="muted">正在读取当前用户的推广信息…</p>';if(!el.promotionDialog.open)el.promotionDialog.showModal();try{const data=await loadPromotion(row,!!retry);showPromotion(data.promotion||null,row,sequence);}catch(error){if(sequence!==state.promotionSequence||!el.promotionDialog.open)return;if(error.data&&error.data.promotion){showPromotion(error.data.promotion,row,sequence);return;}el.promotionBody.innerHTML=`<div class="notice error">${escapeHtml(error.message)}</div><p class="muted">可关闭后重新查看结果。页面不会自动重复提交创建请求。</p>`;if(state.pageActive&&doc.visibilityState!=="hidden"&&(error.network||error.status>=500))state.promotionTimer=setTimeout(()=>pollPromotion(row,sequence),2000);}}
    async function openDetail(row){const sequence=++state.detailSequence;el.detailTitle.textContent=text(row.story_name);el.detailBody.innerHTML='<p class="muted">正在读取详情…</p>';el.detailDialog.showModal();try{const data=await api(`${API}/dramas/${encodeURIComponent(String(row.story_id))}`);if(sequence!==state.detailSequence||!el.detailDialog.open)return;state.detail=data.drama||row;state.detail.promotion_status=data.promotion?data.promotion.status:row.promotion_status;el.detailTitle.textContent=text(state.detail.story_name);el.detailBody.innerHTML=detailHtml(state.detail);}catch(error){if(sequence===state.detailSequence)el.detailBody.innerHTML=`<div class="notice error">${escapeHtml(error.message)}</div>`;}}
    let channelLinkRevision = 0;
    el.promotionBody.addEventListener("change", event => {
      const form = event.target.closest("[data-channel-link]");
      if (!form) return;
      channelLinkRevision++;
      form.querySelector(".channel-link-result").hidden = true;
      form.querySelector("input").value = "";
      form.querySelector("[data-link-status]").textContent = "";
      form.querySelector('[type="submit"]').disabled = false;
    });
    el.promotionBody.addEventListener("submit", async event => {
      const form = event.target;
      if (!form.matches("[data-channel-link]")) return;
      event.preventDefault();
      const platform = form.elements.platform.value;
      if (!platform || !state.allowed || !state.promotionRow) return;
      const revision = ++channelLinkRevision;
      const status = form.querySelector("[data-link-status]");
      const submit = form.querySelector('[type="submit"]');
      const result = form.querySelector(".channel-link-result");
      const query = new URLSearchParams({platform, destination: form.elements.destination.value});
      const story = encodeURIComponent(state.promotionRow.story_id);
      submit.disabled = true;
      result.hidden = true;
      status.textContent = "正在读取统计短链…";
      try {
        const response = await api(`${API}/dramas/${story}/promotion/short-link?${query}`, {method:"POST", body:"{}"});
        if (revision !== channelLinkRevision || !form.isConnected) return;
        if (!/^https:\/\/ai\.yingliangads\.com\/m\/[A-Za-z0-9_-]{16}$/.test(response.short_url || "")) {
          throw new Error("暂未取得有效短链，请重试。");
        }
        form.querySelector("input").value = response.short_url;
        status.textContent = "";
        result.hidden = false;
      } catch (error) {
        if (revision === channelLinkRevision) status.textContent = error.message;
      } finally {
        if (revision === channelLinkRevision) submit.disabled = false;
      }
    });
    async function writeClipboard(value) {
      if (root.isSecureContext && root.navigator.clipboard) {
        try { await root.navigator.clipboard.writeText(value); return; }
        catch (_) { /* Try the browser's selection-based copy below. */ }
      }
      const box = doc.createElement("textarea");
      const previous = doc.activeElement;
      box.value = value;
      box.readOnly = true;
      box.style.cssText = "position:fixed;left:-9999px;top:0";
      (doc.querySelector("dialog[open]") || doc.body).appendChild(box);
      try {
        box.select();
        if (!doc.execCommand("copy")) throw new Error("复制失败");
      } finally {
        box.remove();
        if (previous) previous.focus({preventScroll: true});
      }
    }
    async function copyRecentIds(kind) {
      if (!state.allowed || copyingRecent) return;
      const label = kind === "story" ? "短剧 ID" : "资源 ID";
      const feedback = el.recentCopyStatus, manual = el.recentCopyManual;
      copyingRecent = true;
      updateRecentButtons();
      manual.hidden = true;
      manual.value = "";
      feedback.textContent = `正在读取近 24 小时新上架的${label}…`;
      try {
        const data = await api(`${API}/recent-ids?kind=${kind}`);
        if (!state.allowed || !state.pageActive) return;
        if (!Array.isArray(data.ids)) throw new Error("读取 ID 失败，请重试。");
        if (!data.ids.length) {
          feedback.textContent = data.story_count
            ? `近 24 小时新上架的 ${count(data.story_count)} 部短剧均未匹配到唯一资源 ID。`
            : "近 24 小时没有新上架的短剧。";
          return;
        }
        const value = data.ids.join("\n");
        const missing = data.unmapped_count ? ` ${count(data.unmapped_count)} 部短剧未匹配到唯一资源 ID，已跳过。` : "";
        try {
          await writeClipboard(value);
          feedback.textContent = `已复制 ${count(data.ids.length)} 个${label}，每行一个。${missing}`;
        } catch (_) {
          manual.value = value;
          manual.hidden = false;
          manual.focus();
          manual.select();
          feedback.textContent = `请手动复制下方已选中的 ${count(data.ids.length)} 个${label}。${missing}`;
        }
      } catch (error) {
        if (state.allowed) feedback.textContent = error.message;
      } finally {
        copyingRecent = false;
        updateRecentButtons();
      }
    }
    el.copyRecentStories.addEventListener("click", () => copyRecentIds("story"));
    el.copyRecentResources.addEventListener("click", () => copyRecentIds("resource"));
    async function copy(key) {
      let value;
      if (key === "channel_link") value = byId("channelShortValue").value;
      else if (key === "netdisk") value = state.detail && (state.detail.baidu_link || state.detail.baiduLink);
      else value = state.promotion && state.promotion[key];
      if (key === "deep_link" || key === "home_link") value = safeUrl(value);
      if (!value) { toast("暂无可复制的内容。",true); return; }
      try {
        await writeClipboard(String(value));
        toast("已复制。");
      } catch (_) { toast("复制失败，请选中内容后手动复制。",true); }
    }
    doc.addEventListener("click",event=>{const close=event.target.closest("[data-close]");if(close){byId(close.dataset.close).close();return;}const copyButton=event.target.closest("[data-copy]");if(copyButton){copy(copyButton.dataset.copy);return;}const action=event.target.closest("[data-action]");if(!action)return;event.preventDefault();if(action.dataset.action==="retry-promotion"){if(state.promotionRow)openPromotion(state.promotionRow,true);return;}const id=action.dataset.storyId;const row=state.rows.find(item=>String(item.story_id)===id)||(state.detail&&String(state.detail.story_id)===id?state.detail:null);if(!row)return;if(action.dataset.action==="materials"||action.dataset.action==="material-status")openMaterial(row,action.dataset.action==="materials");else if(action.dataset.action==="detail")openDetail(row);else if(action.dataset.action==="promotion"){if(el.detailDialog.open)el.detailDialog.close();openPromotion(row);}});
    el.promotionDialog.addEventListener("close",()=>{state.promotionSequence++;clearTimeout(state.promotionTimer);});el.detailDialog.addEventListener("close",()=>state.detailSequence++);
    [el.detailDialog,el.promotionDialog,el.materialDialog].forEach(dialog=>dialog.addEventListener("click",event=>{if(event.target===dialog){const rect=dialog.getBoundingClientRect();if(event.clientX<rect.left||event.clientX>rect.right||event.clientY<rect.top||event.clientY>rect.bottom)dialog.close();}}));
    el.filterForm.addEventListener("submit",event=>{event.preventDefault();state.page=1;fetchRows();});el.resetFiltersBtn.addEventListener("click",()=>{el.filterForm.reset();state.page=1;fetchRows();});[el.languageFilter,el.statusFilter,el.typeFilter,el.audioFilter].forEach(select=>select.addEventListener("change",()=>{state.page=1;fetchRows();}));el.pageSize.addEventListener("change",()=>{state.size=Number(el.pageSize.value);state.page=1;fetchRows();});el.prevPage.addEventListener("click",()=>{if(state.page>1){state.page--;fetchRows();}});el.nextPage.addEventListener("click",()=>{if(state.page<Math.ceil(state.total/state.size)){state.page++;fetchRows();}});el.refreshBtn.addEventListener("click",()=>{fetchRows();pollSync();});el.syncBtn.addEventListener("click",startSync);
    el.loginBtn.addEventListener("click",async()=>{if(root.UiTopbar){await root.UiTopbar.handleAuthAction({auth:state.auth,api,afterLogout:()=>root.location.reload()});}else if(state.auth.authenticated){await api("/api/auth/logout",{method:"POST",body:"{}"}).catch(()=>{});root.location.reload();}else root.location.assign(`/api/auth/feishu/login?next=${encodeURIComponent(root.location.pathname)}`);});
    root.addEventListener("pagehide",()=>{state.pageActive=false;stopPolling();listReads.cancel();syncReads.cancel();});
    root.addEventListener("pageshow",()=>{state.pageActive=true;if(state.allowed){pollSync();watchMaterials(true);}});
    doc.addEventListener("visibilitychange",()=>{
      if(doc.visibilityState==="hidden"){stopPolling();syncReads.cancel();return;}
      if(state.allowed){pollSync();watchMaterials(true);if(el.promotionDialog.open&&state.promotionRow&&(!state.promotion||ACTIVE_PROMOTION.has(state.promotion.status)))pollPromotion(state.promotionRow,state.promotionSequence);}
    });
    languageOptions();
    // Consume early failures immediately; no catalogue data is rendered before real auth.
    const authRead=settled(api("/api/ui/topbar"));
    const firstRows=settled(listReads.load(listUrl()));
    const firstSync=settled(syncReads.load(`${API}/sync-runs/latest`));
    const authResult=await authRead;
    if(!state.accessDenied)state.auth=authResult.error?{authenticated:false}:authResult.data;
    renderAuth();
    if(root.QuickNav)root.QuickNav.render({container:el.quickNav,activeKey:"moboreelsLibrary",auth:state.auth,onNavigate:item=>{if(item&&item.href)root.location.assign(item.href);}}).catch(()=>{});
    if(state.allowed){fetchRows(firstRows);pollSync(firstSync);}else{el.syncStatus.textContent="登录后查看";}
  }
  const exported={escapeHtml,safeUrl,coverUrl,bindCoverImage,updatePromotionButtons,createReadLoader,language,fee,formatUTC,promotionButton,runModel,renderRow,detailHtml,promotionHtml,createPromotionLoader};
  if(typeof module!=="undefined"&&module.exports)module.exports=exported;
  if(root.document){if(root.document.readyState==="loading")root.document.addEventListener("DOMContentLoaded",boot,{once:true});else boot();}
})(typeof window!=="undefined"?window:globalThis);
