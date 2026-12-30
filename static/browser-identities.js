// State stays in this tab. Proxy secrets and stream tickets never enter URLs or local storage.
const $ = id => document.getElementById(id);
const esc = value => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;")
  .replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#39;");
const part = value => encodeURIComponent(value);
const find = (items, id) => items.find(item => String(item.id) === String(id));
const button = (text, act, id = "", style = "", disabled = false) =>
  `<button type="button" data-act="${act}" data-id="${esc(id)}" class="${style}" ${disabled ? "disabled" : ""}>${esc(text)}</button>`;
const link = item => `<a class="btn link" href="?open=${part(item.id)}" target="_blank" rel="noopener">独立页 ↗</a>`;
const opt = (value, label, current) => `<option value="${esc(value)}" ${String(value) === String(current) ? "selected" : ""}>${esc(label)}</option>`;
const choices = (options, current) => Object.entries(options).map(([k,v]) => opt(k,v,current)).join("");
const tag = (text, style = "") => `<span class="tag ${style}">${esc(text)}</span>`;
const small = value => `<small>${esc(value)}</small>`;
const field = (name, html, wide = false) => `<label class="field ${wide ? "wide" : ""}">${esc(name)}${html}</label>`;
const row = (...parts) => `<div class="actions">${parts.join("")}</div>`;
const empty = (title, text = "", actions = "") =>
  `<section class="panel empty"><h3>${esc(title)}</h3><p>${esc(text)}</p>${actions}</section>`;
const heading = (title, text, actions = "") =>
  `<div class="between"><div><h2>${esc(title)}</h2><p>${esc(text)}</p></div>${actions}</div>`;
const dt = value => value ? new Date(value).toLocaleString("zh-CN", {hour12:false}) : "—";
const countries = new Intl.DisplayNames(["zh-CN"], {type:"region"});
const country = code => /^[A-Z]{2}$/.test(code) ? countries.of(code) : "未设置";
const states = {unassigned:"待分配",stopped:"已停止",starting:"启动中",running:"运行中",stopping:"停止中",unknown:"待核实",error:"异常"};
const requestStates = {pending:"待审批",approved:"已批准 · 待开通",rejected:"已驳回",cancelled:"已撤回"};
const health = {pending:"待检测",ok:"正常",mismatch:"国家不符",unknown:"待复核",error:"异常",changed:"IP 已变化"};
const stateTag = p => tag(states[p.state] || p.state, p.state === "running" ? "good" : p.state === "error" ? "bad" :
  ["unknown","unassigned","starting","stopping"].includes(p.state) ? "amber" : "");
const reqTag = r => tag(requestStates[r.status] || r.status, r.status === "pending" ? "amber" : r.status === "approved" ? "good" : "");
const engine = p => p?.firefox_pilot ? "Firefox" : p?.windows_pilot ? "Windows" : "Chrome";
const identity = p => `<div class="identity"><span class="cc" data-country="${esc(p.country)}">${esc(p.country)}</span>
  <div><strong>${esc(p.name)}</strong>${small([country(p.country),p.runtime_node && p.runtime_node+"节点",engine(p),p.idle_minutes ? `空闲 ${p.idle_minutes} 分钟` : "常驻"].filter(Boolean).join(" · "))}</div></div>`;
function table(headers, rows, responsive = true) {
  return `<div class="panel table-wrap ${responsive ? "responsive" : ""}"><table><thead><tr>${headers.map(h =>
    `<th scope="col">${h === "操作" ? '<span class="right">操作</span>' : esc(h)}</th>`).join("")}</tr></thead>
    <tbody>${rows.map(cells => `<tr>${cells.map((cell,i) => `<td data-label="${esc(headers[i])}">${cell}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}

let auth, actor, current = "profiles", page = 0, busy = false, denied = false;
let defaultFirefox = false;
let data = {profiles:[], proxies:[], nodes:[], workers:[], requests:[], audit:[]};
let filters = {name:"", country:"", state:"", owner:"", scope:"", request:""};
let editor = null, review = null, stream = null, activeId = "", opened = [], clipboardTarget = null;
let smooth = true;
const appleKeyboard = /Mac|iPhone|iPad/.test(navigator.platform);
const pasteShortcut = appleKeyboard ? "⌘V" : "Ctrl+V";
const standalone = new URLSearchParams(location.search).get("open");
function notice(message = "", style = "") {
  const box = $("modal").open ? $("dialogNotice") : $("notice");
  if (!box) return;
  box.hidden = !message;
  box.className = `info ${style}`;
  box.textContent = message;
  if (message && box.getBoundingClientRect().top < 0) box.scrollIntoView({block:"nearest"});
}
function gate(message, login) {
  denied = true;
  ++page;
  disconnect();
  closeModal();
  data = {profiles:[], proxies:[], nodes:[], workers:[], requests:[], audit:[]};
  $("sections").hidden = true;
  $("content").innerHTML = empty(message, login ? "登录后可继续使用浏览器身份。" : "请联系管理员检查浏览器身份权限。",
    row(login ? button("飞书登录","login","","primary") : "", '<a class="btn" href="/">返回首页</a>'));
}
async function fetchJSON(url, options = {}) {
  const resp = await fetch(url, {credentials:"same-origin",cache:"no-store", ...options,
    headers:{"Content-Type":"application/json","Accept":"application/json"}});
  const result = await resp.json().catch(() => null);
  if (resp.status === 401 || resp.redirected) {
    gate("请先登录 AI 后台", true);
    throw new Error("登录已失效");
  }
  if (resp.status === 403 && ["/api/browser/session","/api/browser/profiles"].includes(url) && !options.method) {
    gate("没有浏览器身份权限", false);
  }
  if (!resp.ok || !result || result.ok === false) {
    throw new Error(result?.error || result?.message || `请求失败（${resp.status}）`);
  }
  return result;
}
const api = (path, method, body) => fetchJSON("/api/browser" + path, method ?
  {method, body:JSON.stringify(body ?? {})} : {});
const profilePath = id => "/profiles/" + part(id);
const endpoints = {profiles:"/profiles",proxies:"/proxies",requests:"/ip-requests",nodes:"/nodes",audit:"/audit"};
async function load(keys, token) {
  const entries = await Promise.all(keys.map(async key => [key, (await api(endpoints[key])).items]));
  if (token !== page || denied) return false;
  Object.assign(data, Object.fromEntries(entries));
  return true;
}
function tabs() {
  const sections = {profiles:"身份列表", viewer:"操作窗口", proxies:"代理池", requests:actor.admin ? "IP 审批" : "我的申请"};
  if (actor.admin) Object.assign(sections, {nodes:"出口节点",workers:"运行节点",audit:"操作记录"});
  const pending = data.requests.filter(r => r.status === "pending").length;
  $("sections").hidden = false;
  $("sections").innerHTML = Object.entries(sections).map(([id,label]) =>
    `<button type="button" data-act="section" data-id="${id}" ${id === current ? 'aria-current="page"' : ""}>${label}${id==="requests" && pending ? `<span class="number">${pending}</span>` : ""}</button>`).join("");
}
function closeModal() {
  clipboardTarget = null;
  $("modal").close();
  $("modal").replaceChildren();
}
function modal(title, body) {
  $("modal").innerHTML = `<div class="between"><h2 id="dialogTitle">${esc(title)}</h2>${button("关闭","close","","small")}</div>
    <div id="dialogNotice" role="alert" hidden></div>${body}`;
  $("modal").showModal();
}
async function go(view, id) {
  if (view === "viewer") return showViewer(id || activeId);
  const token = ++page;
  disconnect();
  closeModal();
  notice();
  editor = review = null;
  current = view;
  tabs();
  if (view==="workers") return workersPage(token);
  $("content").innerHTML = empty("正在读取…");
  const keys = {profiles:["profiles","requests"],proxies:["proxies","nodes"],requests:["requests"],nodes:["nodes"],audit:["audit"]};
  if (!await load(keys[view], token)) return;
  tabs();
  $("content").innerHTML = ({profiles:profilesPage,proxies:proxiesPage,requests:requestsPage,nodes:nodesPage,audit:auditPage})[view]();
  renderRows();
}
function renderRows() {
  if ($("rows")) $("rows").innerHTML = ({profiles:profileRows,proxies:proxyRows,requests:requestRows})[current]();
}
function profilesPage() {
  const items = data.profiles;
  const nums = [["身份总数",items.length],["运行中",items.filter(p => p.state==="running").length],
    ["已停止",items.filter(p => p.state==="stopped").length],["待分配",items.filter(p => p.state==="unassigned").length]];
  const countries = [...new Set(items.map(p => p.country))].sort();
  const owners = Object.fromEntries(items.map(p => [p.owner_id,p.owner_name]));
  if (!countries.includes(filters.country)) filters.country = "";
  if (!Object.hasOwn(owners,filters.owner)) filters.owner = "";
  return heading(actor.admin ? "全部身份" : "我的身份","断开画面后，常驻身份继续运行。登录有效期由网站决定。",button("＋ 新建身份","new","","primary")) +
    `<div class="stats">${nums.map(([k,v]) => `<div class="stat"><span>${k}</span><b>${v}</b></div>`).join("")}</div>
    <div class="toolbar row">
      <input type="search" data-filter="name" value="${esc(filters.name)}" placeholder="搜索名称、IP 或代理" aria-label="搜索身份">
      <select data-filter="country" aria-label="筛选国家">${opt("","全部国家",filters.country)}${countries.map(c=>opt(c,country(c),filters.country)).join("")}</select>
      <select data-filter="state" aria-label="筛选状态">${choices({"":"全部状态",...states},filters.state)}</select>
      ${actor.admin ? `<select data-filter="owner" aria-label="筛选创建人">${choices({"":"全部创建人",...owners},filters.owner)}</select>` : ""}
      ${button("重置筛选","clearFilters","","link small")}</div><div id="rows"></div>`;
}
function profileRows() {
  const items = data.profiles.filter(p => (!filters.country || p.country===filters.country) &&
    (!filters.state || p.state===filters.state) && (!filters.owner || p.owner_id===filters.owner) &&
    [p.name,p.exit_ip,p.proxy_name].join(" ").toLowerCase().includes(filters.name.trim().toLowerCase()));
  if (!items.length) return data.profiles.length ? empty("没有符合条件的身份","请检查筛选条件。") :
    empty("还没有浏览器身份","可以先保存草稿，有同国出口后再启动。",row(button("新建身份","new","","primary")));
  return table(["身份 / 策略","出口 / 实际 IP","运行状态",actor.admin?"创建人 / 控制人":"控制人","操作"],items.map(p => {
    const r = find(data.requests,p.request_id);
    const canOpen = p.proxy_id && !["stopping","unknown"].includes(p.state);
    return [identity(p), esc(p.proxy_name || "未分配")+small(p.exit_ip || "—"),
      stateTag(p)+(p.detail ? small(p.detail) : "")+(p.pending ? small("配置待生效") : ""),
      (actor.admin ? esc(p.owner_name)+small(p.controller || "无人操作") : esc(p.controller || "—")),
      row(canOpen ? button(p.state==="running" ? "打开" : "启动并打开","open",p.id,"primary") : "",
          canOpen ? link(p) : "", r ? button(requestStates[r.status]||"查看申请","request",r.id,"link") : "",
          button("配置","edit",p.id),p.state==="running" ? button("停止","stop",p.id,"danger") : "")];
  }));
}


function countrySelect(current) {
  const codes = [...new Set(["JP","US","KR","DE","MX","GB","BR","ES","FR","CA","AU","IN","TH","ID","SG","MY","PH","VN","TR","PL","AE","CN","HK","TW",
    ...data.nodes.map(n=>n.country),...data.proxies.map(p=>p.country),current].filter(Boolean))];
  return `<select id="country" required>${codes.map(c=>opt(c,`${country(c)} · ${c}`,current)).join("")}
    <option value="_">其他国家或地区…</option></select>`;
}
async function edit(id, reapply = false) {
  const token = ++page;
  if (!await load(["profiles","requests","proxies","nodes"],token)) return;
  const p = id && find(data.profiles,id);
  if (id && !p) throw new Error("身份已不存在或无权访问。");
  const r = p && find(data.requests,p.request_id);
  const locked = r && ["pending","approved"].includes(r.status);
  editor = {profile:p || null, locked, nonce:crypto.randomUUID(), preferred:p?.pending?.proxy_id || p?.proxy_id};
  const running = p && ["running","starting","stopping","unknown"].includes(p.state);
  const firefox = p ? p.firefox_pilot || p.windows_pilot : defaultFirefox;
  $("content").innerHTML = `<form id="profileForm" class="panel form-panel">
    ${heading(p ? "身份配置" : "新建身份", p ? p.owner_name : "国家按账号所属地填写。",button("返回列表","section","profiles","link"))}
    ${running ? '<div class="info">代理修改将在当前窗口正常停止后生效，届时会重新检查目标代理的名额。</div>' : ""}
    ${p?.pending ? `<div class="between info amber">代理修改待生效。当前出口为 ${esc(p.proxy_name || "未分配")}。${button("撤销待生效修改","discard",p.id,"small")}</div>` : ""}
    <div class="grid">
      ${field("身份名称",`<input id="name" required maxlength="80" placeholder="例如日语频道 01" value="${esc(p?.name)}">`)}
      ${field("账号所属国家",countrySelect(p?.country || "JP") + '<input id="countryCode" type="text" pattern="[A-Za-z]{2}" maxlength="2" placeholder="输入两位国家码" hidden>')}
      ${locked ? `<div class="wide info">该身份已有申请 · ${reqTag(r)} ${button("查看申请","request",r.id,"link")}</div>` : ""}
      <fieldset class="field wide" ${locked ? "disabled hidden" : ""}>
        <legend>IP 分配方式</legend>
        <div class="choices">
          <label><input type="radio" name="mode" id="existingIP" checked><span>使用已有 IP<small>选择公共池或私人池</small></span></label>
          <label><input type="radio" name="mode" id="newIP"><span>申请新 IP<small id="nodeHint"></small></span></label>
        </div>
      </fieldset>
      <div class="wide info amber" id="placeNote" role="status" hidden></div>
      <label class="field wide" id="proxyBox">同国出口<select id="proxy"></select><small id="proxyHint"></small></label>
      ${firefox ? field("浏览器", `<input id="browserEngine" readonly value="Firefox ESR · ${p?.windows_pilot ? "Windows" : "Linux"}"><small>${p ? "" : "新建身份默认使用 Firefox。"}使用浏览器默认 UA，每个身份独立保存登录资料。</small>`) : field("UA 字符串", p
        ? `<textarea id="ua" rows="3" readonly spellcheck="false" aria-describedby="uaHelp">${esc(p.ua)}</textarea><small id="uaHelp">已固定，每次打开都使用此 UA。</small>`
        : `<input id="ua" readonly value="创建时随机分配" aria-describedby="uaHelp"><small id="uaHelp">每个身份的 UA 都不同，保存后固定。</small>`, Boolean(p))}
      ${field("运行策略",`<select id="policy">${choices({always:"默认常驻",idle:"空闲后关闭"},p?.idle_minutes ? "idle" : "always")}</select>`)}
      ${field("空闲时长（分钟）",`<input id="minutes" type="number" min="1" max="43200" step="1" value="${esc(p?.idle_minutes || 30)}"><small>最后一个操作页断开后开始计时</small>`)}
    </div>
    <div id="formNote" class="info"></div>
    <div class="actions">${p?.proxy_id && !running ? button("解绑出口","unbind",p.id,"danger") : ""}${button("取消","section","profiles","link")}<button class="primary" id="saveProfile" type="submit">保存</button></div>
  </form>`;
  $("name").disabled = Boolean(locked);
  $("country").disabled = Boolean(locked || running && p.proxy_id);
  if (reapply && !locked) $("newIP").checked = true;
  syncProfile();
}
function selectedCountry() {
  return $("country").value === "_" ? $("countryCode").value.trim().toUpperCase() : $("country").value;
}
function syncProfile() {
  const p = editor.profile;
  const cc = selectedCountry();
  const valid = /^[A-Z]{2}$/.test(cc);
  const nodes = data.nodes.filter(n=>n.enabled && n.country===cc);
  const proxies = data.proxies.filter(q=>q.country===cc && (q.scope==="public" || q.owner_id===(p?.owner_id || actor.id)) &&
    (q.available || q.id===p?.proxy_id || q.id===p?.pending?.proxy_id));
  const eligible = !!nodes.length && !p?.proxy_id && !editor.locked;
  $("countryCode").hidden = $("country").value !== "_";
  $("countryCode").disabled = $("countryCode").hidden;
  $("countryCode").required = !$("countryCode").hidden;
  $("minutes").disabled = $("policy").value !== "idle";
  $("minutes").required = !$("minutes").disabled;
  $("minutes").parentElement.hidden = $("minutes").disabled;
  $("newIP").disabled = !eligible;
  $("nodeHint").textContent = p?.proxy_id ? "当前身份已绑定出口" : nodes.length ? "逐单提交管理员审批" : "暂无可用出口服务器";
  if (!eligible) $("existingIP").checked = true;
  const fresh = $("newIP").checked;
  const prior = $("proxy").value || editor.preferred;
  $("proxyBox").hidden = fresh || editor.locked;
  $("proxy").innerHTML = proxies.map(q=>opt(q.id,
    `${q.name} · ${q.scope==="public"?"公共":"私人"} · ${q.exit_ip || "待检测"} · ${q.bound_count}/${q.max_bindings}${q.id===p?.proxy_id ? "（当前）":""}`,prior)).join("") +
    (p?.proxy_id ? "" : opt("", "暂不绑定，保存为待分配", ""));
  if (prior && find(proxies,prior)) $("proxy").value = prior;
  if (!prior && !editor.chosen && proxies.length) $("proxy").value=proxies[0].id;
  $("proxyHint").textContent = proxies.length ? "仅可新选同国、检测通过且有余额的出口。" : "没有可用的同国出口。";
  $("placeNote").hidden = editor.locked || !valid || !!nodes.length;
  $("placeNote").textContent = `${country(cc)}暂无可用出口服务器，不能申请新 IP。请等待管理员接入，不会自动购买服务器。`;
  $("formNote").textContent = fresh ? `${country(cc)} · 1 个新 IP。每笔申请需管理员审批。当前未启用云端采购，审批通过后仍等待开通。` :
    editor.locked ? "等待申请处理期间，可以修改运行策略。" :
    $("proxy").value ? "仅使用选定的出口，不会申请新 IP。" : "仅保存身份草稿，不提交 IP 申请。";
  $("saveProfile").disabled = !valid || Boolean(p?.proxy_id && !$("proxy").value);
  $("saveProfile").textContent = fresh ? "提交审批" : editor.locked || p?.proxy_id ? "保存配置" : $("proxy").value ? "保存并打开" : "保存为待分配";
}
async function saveProfile() {
  const p = editor.profile;
  const body = {name:$("name").value.trim(),idle_minutes:$("policy").value==="idle"?Number($("minutes").value):0,
    request_id:editor.nonce};
  const fresh = $("newIP").checked;
  const proxy = $("proxy").value;
  if (!editor.locked) {
    body.country = selectedCountry();
    if (fresh) body.ip_mode = "new";
    else if (proxy) Object.assign(body,{ip_mode:"existing",proxy_id:proxy});
    else body.ip_mode = "draft";
  }
  if (p) body.version = p.version;
  const result = await api(p ? profilePath(p.id) : "/profiles",p ? "PATCH":"POST",body);
  if (fresh) {
    await go("requests");
    notice("申请已提交，等待管理员审批。未下单。","good");
  } else if (!editor.locked && proxy && !p?.proxy_id) {
    await showViewer(result.profile.id);
  } else {
    await go("profiles");
    notice("身份配置已保存。","good");
  }
}

function requestsPage() {
  return heading(actor.admin ? "新 IP 审批" : "我的申请","审批通过后等待开通。当前未启用腾讯云采购。") +
    `<div class="toolbar"><select data-filter="request" aria-label="审批状态">${choices({"":"全部状态",...requestStates},filters.request)}</select></div><div id="rows"></div>`;
}
function requestRows() {
  const items = data.requests.filter(r=>!filters.request || filters.request===r.status);
  if (!items.length) return empty("暂无申请","已有出口服务器的国家可在新建身份时申请新 IP。");
  return table(["身份 / 申请人","国家 / 节点","申请时间","状态","操作"],items.map(r=>[
    esc(r.profile_name)+small(r.owner_name),esc(country(r.country))+small(r.node_name),esc(dt(r.created_at)),reqTag(r),
    row(button(actor.admin && r.status==="pending"?"审批":"详情","request",r.id,"small"))]));
}
async function showRequest(id) {
  const r = (await api("/ip-requests/"+part(id))).request;
  review = r;
  const open = r.status === "pending";
  const mine = r.owner_id===actor.id;
  const details = [["申请单",r.id],["申请人",r.owner_name],["浏览器身份",r.profile_name],["申请内容",country(r.country)+" · 1 个新 IP"],
    ["目标节点",r.node_name],["提交时间",dt(r.created_at)],["审批人",r.decided_by],["备注",r.reason]];
  modal(actor.admin ? "新 IP 审批" : "新 IP 申请",`${reqTag(r)}
    <dl>${details.filter(([,v])=>v).map(([k,v])=>`<dt>${k}</dt><dd>${esc(v)}</dd>`).join("")}</dl>
    <div class="info">当前不执行云端采购。批准仅记录这笔申请，实际开通后可能产生 IP 和网络费用。</div>
    ${actor.admin && open ? field("审批备注（可选）",'<textarea id="reason" maxlength="240"></textarea>') : ""}
    ${row(mine && open ? button("撤回申请","cancelRequest",r.id) : "",
      actor.admin && open ? button("驳回","reject",r.id,"danger")+button("批准本次申请","approve",r.id,"primary") : "",
      mine && ["rejected","cancelled"].includes(r.status) ? button("修改后重提","reapply",r.profile_id,"primary") : "")}`);
}
async function decide(act,id) {
  const cancel = act==="cancelRequest";
  if (!review || review.id!==id || review.status!=="pending") return;
  await api(`/ip-requests/${part(id)}/${cancel?"cancel":"decision"}`,"POST",cancel ? {} : {decision:act,reason:$("reason").value});
  await go("requests");
  notice(act==="approve" ? "申请已批准，等待开通。未执行采购。" : cancel ? "已撤回申请。" : "申请已驳回。","good");
}


function proxiesPage() {
  return heading("代理池","每个出口默认绑定一个身份，停止浏览器后保留绑定。",button("批量导入","import","","primary")) +
    `<div class="toolbar row"><select data-filter="scope" aria-label="代理范围">${choices({"":"全部代理",public:"公共池",private:actor.admin?"私人池":"我的私人池"},filters.scope)}</select>
    ${button("检测待检项","checkPending","","small")}</div><div id="rows"></div>`;
}
const ownProxy = q => actor.admin || (q.scope === "private" && q.owner_id === actor.id);
function proxyRows() {
  const items = data.proxies.filter(q=>!filters.scope || filters.scope===q.scope);
  if (!items.length) return empty("暂无可见的代理", "请先由管理员登记出口节点，再按对应地址导入代理。");
  return table(["出口 / 归属","实测 IP / 国家","检测状态","已绑定 / 上限","操作"],items.map(q=>{
    const editable = ownProxy(q);
    return [identityProxy(q),esc(q.exit_ip || "—")+small(country(q.detected_country))+(q.duplicate_ip ? tag("IP 重复","amber") : ""),
      tag(health[q.health] || q.health, q.health==="ok"?"good":"amber")+small(q.checked_at ? dt(q.checked_at):"暂无检测记录")+
        (!q.enabled || !q.node_enabled ? tag(q.enabled?"节点暂停":"代理暂停","bad"):""),
      esc(q.bound_count+" / "+q.max_bindings) + small(q.available?"可绑定":q.bound_count>=q.max_bindings?"已满":"暂停新增"),
      editable ? row(button("检测","check",q.id),button("管理","proxySettings",q.id)) : "—"];
  }));
}
function identityProxy(q) {
  return `<strong>${esc(q.name)}</strong>${small(country(q.country)+" · "+(q.scope==="public"?"公共池":"私人 · "+q.owner_name))}`;
}
function importDialog() {
  const nodes = data.nodes.filter(n=>n.enabled);
  modal("批量导入代理",`<form id="importForm" autocomplete="off">
    ${field("归属",`<select id="scope">${actor.admin ? opt("public","公共池","public"):""}${opt("private","我的私人池",actor.admin?"":"private")}</select>`)}
    <p>可粘贴或选择 UTF-8 CSV。每行依次填写名称、两位国家码、节点 IP、端口、可选的用户名和密码，用英文逗号分隔。</p>
    <details><summary>查看已登记节点（${nodes.length}）</summary>
      ${nodes.length?nodes.map(n=>small(`${n.name} · ${n.country} · ${n.host} · ${n.port}`)).join(""):small("暂无可用节点")}</details>
    <div id="source">
      ${field("文件",'<input type="file" id="csv" accept=".csv,text/csv">')}
      ${field("或粘贴内容",'<textarea id="csvText" rows="5" spellcheck="false" required placeholder="name,country,host,port,username,password"></textarea>')}
    </div>
    <div id="preview" aria-live="polite"></div>
    <div class="actions">${button("重新填写","import")}<button type="submit" class="primary" id="upload">预览</button></div>
  </form>`);
}
async function importCSV(form) {
  const save = Boolean(form.pendingImport);
  const payload = form.pendingImport || {scope:$("scope").value,text:$("csvText").value};
  const result = await api(save ? "/proxies/import":"/proxies/preview","POST",payload);
  if (!form.isConnected) return;
  const c = result.counts;
  const summary = `${save?"已导入":"可导入"} ${save ? c.imported:c.valid} 条，重复 ${c.duplicate} 条，错误 ${c.error} 条`;
  if (save) {
    form.pendingImport = null;
    form.reset();
    await go("proxies");
    notice(summary+"。请检测新导入的出口。", c.error ? "amber":"good");
    return;
  }
  const labels = {valid:"可导入",error:"错误",duplicate:"重复"};
  $("preview").innerHTML = `<strong>${esc(summary)}</strong>`+table(["行号","状态","说明"],result.items.map(r=>
    [esc(r.row),esc(labels[r.status] || r.status),esc(r.message)]),false);
  if (c.valid) {
    form.pendingImport = payload;
    $("source").remove();
    $("scope").disabled = true;
    $("upload").textContent = `导入 ${c.valid} 条有效记录`;
  }
}
async function checkProxies(only) {
  const targets = data.proxies.filter(q=>ownProxy(q) && (only ? q.id===only : q.enabled && q.node_enabled && q.health==="pending"));
  if (!targets.length) return notice("没有可检测的待检代理。");
  const token = page;
  let failures = 0, reason = "";
  for (const [index,q] of targets.entries()) {
    if (token!==page) return;
    notice(`正在检测 ${index+1}/${targets.length} · ${q.name}`);
    try { await api(`/proxies/${part(q.id)}/check`,"POST"); }
    catch (error) { failures++; reason = error.message; }
  }
  if (token!==page || !await load(["proxies"],token)) return;
  renderRows();
  notice(failures ? `${failures} 个检测请求失败。${reason}` : "检测已提交，请核对各出口的状态和检测时间。",failures?"bad":"good");
}
function proxySettings(q) {
  modal("管理代理",`<form id="proxyForm" data-id="${esc(q.id)}">
    <div class="info">${identityProxy(q)} ${esc(q.host)} · ${esc(q.port)}</div>
    ${actor.admin ? field("最大绑定数",`<input id="limit" type="number" required min="1" max="100000" value="${esc(q.max_bindings)}"><small>已绑定 ${esc(q.bound_count)} 个身份。调低上限不会解绑已绑定身份。</small>`) : ""}
    <label><input type="checkbox" id="proxyEnabled" ${q.enabled?"checked":""}> 启用代理</label>
    ${q.health==="changed" ? `<div class="info amber"><label><input type="checkbox" id="acceptIP"> 确认接受变化后的 IP · ${esc(q.exit_ip)}</label></div>`:""}
    <div class="rule"></div><div class="actions"><button class="primary">保存</button></div></form>`);
}
function workerTable(items) {
  if (!items.length) return empty("暂无运行节点","请由运维人员在服务端接入 CPU 节点。");
  return table(["CPU 节点","健康状态","分配策略","已分配","运行中","已预留","容量","检查时间","操作"],items.map(w=>{
    const checked = typeof w.checked_at==="number" && w.checked_at<1e12 ? 1000*w.checked_at : w.checked_at;
    return [
      esc(w.name || w.id) + small(w.local ? "本机" : "远端"),
      w.healthy == null ? tag("待核实","amber") : w.healthy ? tag("正常","good") : tag("异常","bad"),
      w.paused ? tag("暂停新分配","amber") : tag("允许新分配","good"),
      esc(w.assigned ?? "—"),esc(w.running ?? "—"),esc(w.reserved ?? "—"),esc(w.capacity ?? "未设上限"),
      esc(dt(checked)),row(button(w.paused ? "恢复分配" : "暂停分配", "toggleWorker", w.id))
    ];
  }));
}
// CPU placement and egress are independent. Slow worker probes must not lock navigation.
async function loadWorkers(token, update) {
  if (!actor.admin || token!==page || denied) return;
  const path = update ? "/workers/"+part(update.id) : "/workers";
  const panel = $("workerPanel");
  panel.setAttribute("aria-busy","true");
  for (const b of $("content").querySelectorAll("button")) b.disabled = true;
  try {
    const result = await fetchJSON("/api/browser"+path, {
      signal:AbortSignal.timeout(15000),
      ...(update ? {method:"PATCH",body:JSON.stringify({paused:!update.paused})} : {})
    });
    if (page!==token || denied) return;
    if (update) {
      if (result.item?.id!==update.id) throw new Error("无法核实分配状态。");
      data.workers = data.workers.map(w=>w.id===update.id ? result.item : w);
    } else data.workers = result.items;
    panel.innerHTML = workerTable(data.workers);
  } catch (error) {
    if (page!==token || denied) return;
    const single = !update && error.message.includes("未启用多节点管理");
    panel.innerHTML = empty(update?"分配状态未确认，请刷新核实":single?"单机模式":"暂时无法读取运行节点",
      error.name==="TimeoutError" ? "节点查询超时，其他功能仍可使用。" : error.message);
  } finally {
    if (page===token && !denied) {
      panel.removeAttribute("aria-busy");
      for (const b of $("content").querySelectorAll("button")) b.disabled = false;
    }
  }
}
function workersPage(token) {
  if (!actor.admin) return;
  $("content").innerHTML = heading("CPU 运行节点","运行节点承载浏览器实例，出口节点负责各国家的代理线路。",button("刷新节点","section","workers","small")) +
    '<div class="info">暂停分配只停止向该节点分配新身份，已分配身份保留原节点，正在运行的浏览器不会被关闭。节点接入由运维人员在服务端配置。</div>' +
    '<div id="workerPanel" role="status">'+empty("正在读取运行节点…")+'</div>';
  loadWorkers(token);
}
function nodesPage() {
  const items = data.nodes;
  return heading("出口节点","仅登记已部署的腾讯云出口。每个节点地址和端口组合只登记一次。",button("登记节点","node","","primary"))+
    (items.length ? table(["节点 / 国家","地址 / 端口","状态","登记时间","操作"],items.map(n=>[
      esc(n.name)+small(country(n.country)),esc(n.host)+small(n.protocol.toUpperCase()+" · "+n.port),tag(n.enabled?"已启用":"已暂停",n.enabled?"good":""),esc(dt(n.created_at)),
      row(button(n.enabled?"暂停":"启用","toggleNode",n.id))])) : empty("暂无出口节点","没有同国出口服务器时，员工暂时不能申请新 IP。"));
}
function nodeDialog() {
  modal("登记出口节点",`<form id="nodeForm" autocomplete="off">
    <p>只登记已部署的节点，不购买云资源。登记后可导入对应代理。</p>
    ${field("名称",'<input id="nodeName" required maxlength="80">')}
    ${field("两位国家码",'<input id="nodeCountry" pattern="[A-Za-z]{2}" maxlength="2" required placeholder="如 JP">')}
    ${field("代理 IP 地址",'<input id="nodeHost" required>')}
    ${field("协议",'<select id="nodeProtocol"><option value="https">HTTPS</option><option value="http">HTTP</option></select><small>公网认证代理请使用 HTTPS。HTTP 仅适合受保护的网络。</small>')}
    ${field("端口",'<input id="nodePort" type="number" min="1" max="65535" required>')}
    <div class="actions"><button class="primary">确认登记</button></div></form>`);
}
function auditPage() {
  const names = {"node.create":"登记节点","node.enable":"启用节点","node.disable":"暂停出口节点","worker.pause":"暂停 CPU 节点分配","worker.resume":"恢复 CPU 节点分配","proxy.import":"导入代理",
    "proxy.update":"更新代理","proxy.check":"检测出口","profile.create":"创建身份","profile.ua_assign":"为已有身份分配 UA","profile.edit":"修改身份","profile.start":"启动身份",
    "profile.stop":"停止身份","profile.idle_stop":"空闲停止","profile.browser":"切换浏览器","ip.pending":"新 IP 申请","ip.approved":"批准新 IP",
    "ip.rejected":"驳回申请","ip.cancelled":"撤回申请"};
  return heading("操作记录","按时间倒序，最多展示最近 300 条。")+(data.audit.length ?
    table(["时间","操作人","操作","对象编号","结果 / 详情"],data.audit.map(r=>[
      esc(dt(r.created_at)),esc(r.actor_name),esc(names[r.action]||r.action),esc(r.target),esc(r.detail || "—")])) : empty("暂无操作记录"));
}


// When an authority changes, its replacement is a new RFB connection.
// Only a ticket granted by the server can enable input on that connection.
function disconnect() {
  const old = stream;
  stream = null;
  if (old) {
    if (old.prior) disposePrior(old.prior);
    clearInterval(old.poll);
    clearTimeout(old.timer);
    clearTimeout(old.hiddenTimer);
    if (old.rfb) {
      old.rfb.viewOnly = true;
      if (old.socket?.readyState === WebSocket.OPEN) old.rfb.disconnect();
    }
    old.peer?.close();
    old.socket?.close();
  }
  if (clipboardTarget) closeModal();
  $("screen")?.replaceChildren();
}
function isLive(s) { return stream === s && s.page === page && !denied; }
function streamFailure(s, message) {
  if (!isLive(s)) return;
  disconnect();
  $("controls").innerHTML = row(button("重新连接","reconnect","","primary"));
  $("screen").textContent = "画面已断开";
  $("controlText").textContent = message;
  $("controlState").className = "between info amber";
}
function applyQuality(rfb) {
  // Keep the remote desktop size fixed. Adjust only this viewer's Tight encoding.
  rfb.qualityLevel = smooth ? 3 : 6;
  rfb.compressionLevel = smooth ? 4 : 2;
}
function qualityLabel() { return smooth ? "切换到清晰" : "切换到流畅"; }
function updateControl(s, status) {
  if (!isLive(s)) return;
  const control = s.mode === "control";
  const other = status.controller;
  const label = control ? "你正在操作" + (status.viewers ? ` · ${status.viewers} 路旁观` : "") :
    other ? `只读查看 · ${other} 正在操作` : "只读查看 · 当前无人控制";
  const text = (s.route ? s.route+" · " : "") + label + (control ? (s.windows ? " · Windows 冷启动较慢，请等待 Firefox 自动打开，粘贴仅支持单行英文、数字和常用符号" : " · 点选远程输入框后按 " + pasteShortcut + " 粘贴") : "");
  if ($("controlText").textContent === text) return;
  $("controlText").textContent = text;
  $("controlState").className = `between info ${control?"good":"amber"}`;
  const quality = button(qualityLabel(),"quality");
  $("controls").innerHTML = control ? row(quality,button("输入文字","paste"),button(actor.admin?"交还控制权":"释放控制权","release")) :
    row(quality,!other ? button("继续操作","resume","","primary") : actor.admin ? button("接管","takeover","","primary") : "");
}
async function pollControl(s) {
  if (!isLive(s) || s.checking) return;
  s.checking = true;
  try {
    const status = await api(`${profilePath(s.id)}/control?connection_id=${part(s.connection_id)}`);
    if (!isLive(s)) return;
    if (status.mode !== s.mode) {
      disconnect();
      return connect("reconnect");
    }
    s.version = status.version;
    updateControl(s,status);
  } catch (error) { streamFailure(s,error.message); }
  finally { s.checking = false; }
}
async function desktopOffer(s) {
  try {
    const pc = s.peer = new RTCPeerConnection({iceServers:[{urls:"stun:stun.l.google.com:19302"}]});
    const channel = pc.createDataChannel("desktop",{ordered:true,negotiated:true,id:0});
    channel.binaryType = "arraybuffer";
    const gathered = new Promise(done=>{
      const timer = setTimeout(done,2500);
      pc.onicecandidate = ({candidate})=>{
        if (!candidate || candidate.type==="srflx") {
          clearTimeout(timer);
          done();
        }
      };
    });
    await pc.setLocalDescription(await pc.createOffer());
    await gathered;
    const offer = pc.localDescription.sdp;
    if (isLive(s) && offer.length<=12288 && / typ srflx\b/.test(offer)) return {channel,offer};
  } catch { /* Relay remains available when WebRTC is unsupported. */ }
  s.peer?.close();
  s.peer = null;
  return null;
}
async function connect(action, prior) {
  const item = find(data.profiles, activeId);
  const s = {id:activeId,page,mode:"view",prior,windows:!!item?.windows_pilot};
  stream = s;
  $("controls").replaceChildren();
  $("controlText").textContent = "正在连接远程画面…";
  $("controlState").className = "between info";
  $("screen").textContent = s.windows ? "正在连接 Windows 桌面" : "正在连接 " + engine(item);
  s.timer = setTimeout(()=>streamFailure(s,"远程组件加载超时，请重新连接。"),45000);
  try {
    const {default:RFB} = await import("/browser-client/core/rfb.js");
    if (!isLive(s)) return;
    clearTimeout(s.timer);
    s.timer = setTimeout(()=>streamFailure(s,"画面连接超时，请重新连接。"),35000);
    const grant = await api(profilePath(s.id)+"/connections","POST",{
      action, version:prior?.version, connection_id:prior?.connection_id
    });
    if (!isLive(s)) return;
    // Close the old socket only after the server has processed the handoff.
    if (prior) disposePrior(prior);
    s.prior = null;
    s.connection_id = grant.connection_id;
    s.version = grant.version;
    s.mode = grant.mode;
    const socketURL = new URL("/api/browser/stream",location.href);
    socketURL.protocol = location.protocol === "https:" ? "wss:" : "ws:";
    const socket = s.socket = new WebSocket(socketURL,["binary"]);
    socket.binaryType = "arraybuffer";
    const direct = grant.direct_display && window.RTCPeerConnection ? desktopOffer(s) : null;
    const attach = transport=>{
      if (!isLive(s)) return;
      try {
        s.transport = transport;
        s.route = (grant.runtime_node || "") + (transport===socket ? "后台转发" : "直连");
        $("screen").replaceChildren();
        const rfb = s.rfb = new RFB($("screen"),transport,{shared:true});
        applyQuality(rfb);
        rfb.scaleViewport = true;
        rfb.resizeSession = false;
        rfb.viewOnly = s.mode !== "control";
        rfb.addEventListener("connect",()=>{
          if (!isLive(s) || s.rfb!==rfb) return;
          clearTimeout(s.timer);
          s.ready = true;
          s.poll = setInterval(()=>pollControl(s),4000);
          updateControl(s,grant);
          pollControl(s);
        });
        rfb.addEventListener("credentialsrequired",()=>streamFailure(s,"网关未完成远端身份验证。"));
      } catch (error) { streamFailure(s,error.message); }
    };
    socket.addEventListener("open",async()=>{
      const rtc = await direct;
      if (!isLive(s) || socket.readyState!==WebSocket.OPEN) return socket.close();
      socket.send(JSON.stringify({ticket:grant.ticket,offer:rtc?.offer}));
      if (!rtc) return attach(socket);
      const {channel} = rtc;
      channel.addEventListener("open",()=>{
        if (!isLive(s) || !s.peer) return;
        attach(channel);
        if (isLive(s) && channel.readyState==="open") channel.send("ready");
      },{once:true});
      channel.addEventListener("close",()=>{
        if (isLive(s) && s.ready && s.transport===channel) socket.close();
      });
      const signal = async event=>{
        if (!isLive(s) || typeof event.data!=="string") return;
        try {
          const msg = JSON.parse(event.data);
          if (msg.relay) {
            socket.removeEventListener("message",signal);
            s.transport = null;
            s.rfb?.disconnect();
            s.peer?.close();
            s.peer = null;
            attach(socket);
          } else if (msg.answer) {
            await s.peer.setRemoteDescription({type:"answer",sdp:msg.answer});
          }
        } catch { s.peer?.close(); } // The manager switches to relay on failed negotiation.
      };
      socket.addEventListener("message",signal);
    },{once:true});
    socket.addEventListener("close",()=>{
      if (!isLive(s)) return;
      const reconnect = s.ready && s.mode==="control" && !document.hidden;
      streamFailure(s,reconnect?"正在恢复只读画面…":"连接已结束，请重新连接。");
      if (reconnect) connect("reconnect");
    },{once:true});
  } catch (error) {
    streamFailure(s,error.message);
  } finally { if (prior) disposePrior(prior); }
}
function disposePrior(s) {
  if (s.socket?.readyState === WebSocket.OPEN) s.rfb?.disconnect();
  s.peer?.close();
  s.socket?.close();
  s.rfb = s.socket = null;
}
async function handoff(action) {
  const old = stream;
  if (!old?.ready) return;
  old.rfb.viewOnly = true;
  clearInterval(old.poll);
  clearTimeout(old.hiddenTimer);
  old.ready = false;
  await connect(action,old);
}
async function openRunning(token,item,action) {
  const until = Date.now()+90000;
  let p = item;
  if (!["starting","running"].includes(p.state)) {
    if (action) throw new Error("当前实例已停止或状态未知，请回到列表核实。");
    p = (await api(profilePath(p.id)+"/start","POST")).profile;
  }
  while (token===page && p.state==="starting" && Date.now()<until) {
    $("controlText").textContent = engine(item) + " 正在启动，请稍候…";
    await new Promise(done=>setTimeout(done,1200));
    if (token!==page) return;
    p = (await api(profilePath(p.id))).profile;
  }
  if (token!==page) return;
  if (p.state!=="running") throw new Error(p.detail || `当前状态为「${states[p.state]||p.state}」，请刷新列表核实。`);
  if (document.hidden) { $("controlText").textContent="切回前台后连接"; return; }
  await connect(action);
}
async function showViewer(id,action) {
  const token = ++page;
  disconnect();
  closeModal();
  notice();
  current = "viewer";
  tabs();
  // Fetch the viewer while checking the profile and starting the browser.
  import("/browser-client/core/rfb.js").catch(()=>{});
  $("content").innerHTML = empty("正在读取浏览器状态…");
  if (!await load(["profiles"],token)) return;
  if (!id) id = data.profiles.find(p=>p.state==="running")?.id;
  const item = find(data.profiles,id);
  if (!item) {
    $("content").innerHTML = empty(id?"找不到身份或无权查看":"暂无运行中的身份","请从身份列表中打开已配置的身份。",
      row('<a class="btn" href="/browser-identities.html">返回身份列表</a>'));
    return;
  }
  activeId = item.id;
  opened = [activeId,...opened.filter(x=>x!==activeId && find(data.profiles,x))].slice(0,6);
  if (standalone) document.title = item.name+" · 浏览器身份";
  const available = data.profiles.filter(p=>p.proxy_id && !["stopping","unknown"].includes(p.state));
  $("content").innerHTML = `<section class="viewer">
    ${standalone?"":`<div class="between"><div class="tabs">${opened.map(x=>button(find(data.profiles,x).name,"open",x,
      x===activeId?"selected":"",x===activeId)).join("")}</div>
      <select id="switchProfile" aria-label="切换身份">${available.map(p=>opt(p.id,p.name+" · "+country(p.country),activeId)).join("")}</select></div>`}
    <div class="between">${identity(item)}<div class="grow">${esc(item.exit_ip||"待核实")} · ${esc(item.proxy_name||"未分配")}
      ${small(item.firefox_pilot ? "Linux · Firefox ESR" : item.windows_pilot ? "Windows Server 2022 评估版 · Firefox ESR · 独立测试资料" : item.ua || "Chrome 默认 UA")}</div>
      ${row(standalone?"":link(item),button("全屏","fullscreen"),button("断开画面","detach"),button(item.windows_pilot?"关闭 Windows":"停止 " + engine(item),"stop",item.id,"danger"))}
    </div>
    <div class="between info" id="controlState"><b id="controlText" role="status">正在读取实例…</b><div id="controls"></div></div>
    <div id="screen" aria-label="${item.windows_pilot?"Windows 桌面":engine(item) + " 远程画面"}"></div></section>`;
  $("screen").addEventListener("keydown",pasteShortcutDown,true);
  $("screen").addEventListener("paste",pasteFromDevice,true);
  openRunning(token,item,action).catch(error=>{
    if (token!==page) return;
    $("controlText").textContent = error.message;
    $("controlState").className = "between info bad";
    $("controls").innerHTML = row(button("刷新状态","reconnect"));
  });
}
function detach() {
  ++page;
  disconnect();
  if (!standalone) return go("profiles");
  $("content").innerHTML = empty("已断开画面","常驻身份会继续在服务器运行。",row(
    button("重新连接","reconnect","","primary"),'<a class="btn" href="/browser-identities.html">返回列表</a>'));
}
function canPaste(s) {
  return s?.ready && isLive(s) && !document.hidden && s.mode==="control" &&
    !s.rfb.viewOnly && s.socket.readyState===WebSocket.OPEN &&
    (s.transport===s.socket || s.transport?.readyState==="open");
}
function pasteShortcutDown(event) {
  if (!canPaste(stream) || event.altKey || event.isComposing) return;
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase()==="v") {
    // Let the browser dispatch a native paste. noVNC otherwise cancels the
    // default action and pastes stale remote data with a second key sequence.
    event.stopPropagation();
    if (event.repeat) return event.preventDefault();
    // noVNC maps Command to Alt/Super on the remote Linux keyboard.
    if (appleKeyboard && event.metaKey) {
      stream.rfb.sendKey(0xffe9,"MetaLeft",false);
      stream.rfb.sendKey(0xffeb,"MetaRight",false);
    }
  }
}
function pasteFromDevice(event) {
  if (!canPaste(stream) || $("modal").open || !$("screen").contains(document.activeElement)) return;
  event.preventDefault();
  const text = event.clipboardData?.getData("text/plain");
  if (!text) return notice("请复制纯文本，或用「输入文字」发送。","amber");
  if (text.length>10000) return notice("一次最多粘贴 10000 个字符，请分段粘贴。","amber");
  notice();
  sendText(stream,text);
}
function pasteDialog() {
  if (!canPaste(stream)) return;
  clipboardTarget = stream;
  modal("输入文字",`<p>仅发送至当前受控窗口。先在远程页中选中输入框。</p>
    <form id="pasteForm" autocomplete="off">${field("文字",'<textarea required id="pasteText" spellcheck="false" rows="5" maxlength="10000"></textarea>')}
    <div class="actions"><button class="primary">发送并粘贴</button></div></form>`);
}
function sendText(s,text) {
  if (!canPaste(s)) throw new Error("控制权已失效，请重新连接。");
  const rfb = s.rfb;
  if (s.windows) {
    // The VM has no shared clipboard with the host. Limit manual text input
    // to printable keys. In particular, never generate Enter or Tab.
    if (!/^[\x20-\x7e]+$/.test(text) || /[\r\n]/.test(text))
      return notice("Windows 测试仅支持粘贴单行英文、数字和常用符号，请手动输入其他字符。","amber");
    rfb.focus({preventScroll:true});
    rfb.sendKey(0xffe3,"ControlLeft",false);
    rfb.sendKey(0xffe4,"ControlRight",false);
    for (const ch of text) rfb.sendKey(ch.charCodeAt(0),null);
    return;
  }
  if (/^[\x20-\x7e]+$/.test(text)) {
    // RFB ClientCutText carries printable ASCII in one message, without an
    // extra clipboard request round trip. Use noVNC's UTF-8 path otherwise.
    const packet = new Uint8Array(8 + text.length);
    packet[0] = 6;
    new DataView(packet.buffer).setUint32(4,text.length);
    new TextEncoder().encodeInto(text,packet.subarray(8));
    s.transport.send(packet);
  } else rfb.clipboardPasteFrom(text);
  rfb.focus({preventScroll:true});
  rfb.sendKey(0xffe3,"ControlLeft",true);
  rfb.sendKey(0x0076,"KeyV");
  rfb.sendKey(0xffe3,"ControlLeft",false);
}


async function act(action,id) {
  switch(action) {
    case "login": location.assign("/api/auth/feishu/login?next="+encodeURIComponent(location.pathname+location.search)); return;
    case "section": return go(id);
    case "clearFilters": Object.assign(filters,{name:"",country:"",state:"",owner:""}); return go("profiles");
    case "new": return edit();
    case "edit": return edit(id);
    case "discard":
      await api(profilePath(id),"PATCH",{discard_pending:true,version:editor.profile.version});
      return edit(id);
    case "unbind":
      if (!confirm("解绑将释放当前代理名额。身份资料会保留，待重新分配出口后才能启动。")) return;
      await api(profilePath(id),"PATCH",{ip_mode:"draft",version:editor.profile.version});
      return edit(id);
    case "open": return showViewer(id);
    case "stop": {
      const p = find(data.profiles,id);
      if (!confirm(`停止「${p?.name || "当前身份"}」的 ${p?.windows_pilot?"Windows 桌面":engine(p)}？所有操作页将断开，未提交的内容可能丢失。`)) return;
      await api(profilePath(id)+"/stop","POST");
      if (standalone) return detach();
      await go("profiles");
      notice("已提交停止请求，退出后保留登录资料和出口绑定。");
      return;
    }
    case "resume": case "takeover": case "release": return handoff(action);
    case "detach": return detach();
    case "reconnect": return showViewer(activeId,"reconnect");
    case "paste": return pasteDialog();
    case "quality":
      if (!stream?.ready) return;
      smooth = !smooth;
      applyQuality(stream.rfb);
      $("controls").querySelector('[data-act="quality"]').textContent = qualityLabel();
      stream.rfb.focus({preventScroll:true});
      return;
    case "fullscreen": return $("screen").requestFullscreen();
    case "close": return closeModal();
    case "request": return showRequest(id);
    case "reapply": closeModal(); current="profiles"; tabs(); return edit(id,true);
    case "approve": case "reject": case "cancelRequest": return decide(action,id);
    case "import": return importDialog();
    case "check": return checkProxies(id);
    case "checkPending": return checkProxies();
    case "proxySettings": return proxySettings(find(data.proxies,id));
    case "toggleWorker": {
      const worker = find(data.workers,id);
      if (actor.admin && current==="workers" && worker) loadWorkers(page,worker);
      return;
    }
    case "node": return nodeDialog();
    case "toggleNode": {
      const n = find(data.nodes,id);
      if (n.enabled && !confirm(`暂停「${n.name}」？关联出口将不能用于新绑定。`)) return;
      await api("/nodes/"+part(id),"PATCH",{enabled:!n.enabled});
      return go("nodes");
    }
  }
}
async function submit(form) {
  switch(form.id) {
    case "profileForm": return saveProfile();
    case "importForm": return importCSV(form);
    case "proxyForm": {
      const q = find(data.proxies,form.dataset.id);
      const values = {enabled:$("proxyEnabled").checked};
      if (actor.admin) values.max_bindings = Number($("limit").value);
      if ($("acceptIP")?.checked) values.accept_ip=q.exit_ip;
      await api("/proxies/"+part(q.id),"PATCH",values);
      return go("proxies");
    }
    case "nodeForm":
      await api("/nodes","POST",{name:$("nodeName").value.trim(),country:$("nodeCountry").value.toUpperCase(),
        host:$("nodeHost").value.trim(),port:Number($("nodePort").value),protocol:$("nodeProtocol").value});
      return go("nodes");
    case "pasteForm": {
      const target = clipboardTarget, text = $("pasteText").value;
      closeModal();
      return sendText(target,text);
    }
  }
}
async function work(fn, trigger) {
  if (busy) return;
  busy = true;
  notice();
  if (trigger) trigger.disabled = true;
  try { await fn(); }
  catch(error) {
    if (!denied) {
      notice(error.message || "操作失败，请刷新核对。","bad");
      if ($("content").textContent === "正在读取…") $("content").innerHTML = empty("暂时无法读取，请重试。");
    }
  } finally {
    busy = false;
    if (trigger) trigger.disabled = false;
  }
}
document.addEventListener("click",event=>{
  const b = event.target.closest("button[data-act]");
  if (!b || b.disabled) return;
  work(()=>act(b.dataset.act,b.dataset.id),b);
});
document.addEventListener("submit",event=>{
  event.preventDefault();
  work(()=>submit(event.target),event.submitter);
});
document.addEventListener("input",event=>{
  if (event.target.dataset.filter) {
    filters[event.target.dataset.filter] = event.target.value;
    renderRows();
  }
  if (event.target.id==="countryCode") syncProfile();
});
document.addEventListener("change",event=>{
  const el = event.target;
  if (el.id==="csv" && el.files.length) {
    const text = $("csvText");
    work(async()=>{
      if (el.files[0].size>2000000) throw new Error("CSV 文件过大，请拆分为小于 2 MB 的文件。");
      text.value = await el.files[0].text();
    });
  }
  if (el.id==="proxy") editor.chosen = true;
  if (["country","existingIP","newIP","proxy","policy"].includes(el.id)) syncProfile();
  if (el.id==="switchProfile") work(()=>showViewer(el.value));
});
$("modal").addEventListener("cancel",event=>{event.preventDefault();closeModal();});
$("sidebarButton").addEventListener("click",()=>{
  const mobile = matchMedia("(max-width:1100px)").matches;
  document.body.classList.toggle(mobile ? "show-nav":"narrow");
});
document.addEventListener("visibilitychange",()=>{
  if (current!=="viewer" || !activeId || denied || !$("screen")) return;
  if (document.hidden) {
    const s = stream;
    // Briefly switching tabs to copy text must not surrender an active grant.
    if (s?.ready && s.mode==="control") {
      s.hiddenTimer = setTimeout(()=>{
        if (document.hidden) streamFailure(s,"页面已隐藏，暂停传输。");
      },30000);
    } else if (s) streamFailure(s,"页面已隐藏，暂停传输。");
  } else if (stream) {
    clearTimeout(stream.hiddenTimer);
    if (stream.ready) pollControl(stream);
  } else {
    connect("reconnect");
  }
});
window.addEventListener("pagehide",()=>{++page;disconnect();closeModal();});
window.addEventListener("pageshow",event=>{if(event.persisted) location.reload();});

async function init() {
  if (standalone) document.body.classList.add("standalone");
  auth = await fetchJSON("/api/ui/topbar").catch(()=>({authenticated:false}));
  window.QuickNav?.render({container:"#quickNav",auth,activeKey:"browserIdentities"})?.catch(()=>{});
  window.UiTopbar?.render({auth,userCard:"#userCard",authButton:"#authButton"});
  $("authButton").textContent = auth.authenticated ? "退出登录" : "登录";
  $("authButton").addEventListener("click",async()=>{
    disconnect();
    if (window.UiTopbar) await window.UiTopbar.handleAuthAction({auth,api:fetchJSON});
    else if (!auth.authenticated) await act("login");
    else { await fetchJSON("/api/auth/logout",{method:"POST",body:"{}"}); location.reload(); }
  });
  $("refreshPage").addEventListener("click",()=>location.reload());
  if (denied) return;
  const session = await api("/session");
  actor = session.actor;
  defaultFirefox = session.default_browser === "firefox";
  if (!actor?.id) return gate("请先登录 AI 后台",true);
  $("subtitle").textContent = actor.admin ? "管理所有身份、出口节点与新 IP 审批" : "管理自己的浏览器身份和出口";
  if (!window.UiTopbar) $("userCard").textContent = actor.name;
  await go(standalone ? "viewer":"profiles",standalone);
}
work(init);
