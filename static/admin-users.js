// Loaded only on the administrator's user directory view.
const style = document.createElement("link");
style.rel = "stylesheet";
style.href = import.meta.url.replace("admin-users.js", "admin-users.css");
document.head.appendChild(style);

const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({
  "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"
}[c]));
const fold = value => String(value ?? "").toLowerCase().replace(/[\s_·（）()/-]/g, "");
const matches = (value, q) => q.trim().toLowerCase().split(/\s+/).every(term => fold(value).includes(fold(term)));
const roleAdmin = u => u.role === "admin";
const names = {
  tt_accounts: "TikTok 账号授权与手动发布", tt_promotion_channels: "TikTok 频道管理（新版）",
  tt_promotion_auto: "TikTok 自动发布（新版）", tt_posts: "TikTok 旧版发布",
  x_accounts: "X 账号与发布", x_material_effects: "社媒素材效果",
  fb_video_publish: "Facebook 主页与视频发布", fb_page_posts: "Facebook 自动发布",
  youtube_auto_publish: "YouTube 频道与自动发布", youtube_shorts: "YouTube Shorts 自动发布",
  social_analytics: "社媒效果与图片日报", x_video_publish: "X 个人视频发布（独立权限）"
};
const legacy = new Set(["tt_posts", "x_video_publish"]);
const priority = ["TikTok 社媒", "Facebook 社媒", "X平台推广", "YouTube 社媒", "数据报表"];
function sortGroup(group) {
  if (group === "已下线") return 100;
  if (group === "旧版与其他") return 99;
  return priority.includes(group) ? priority.indexOf(group) : 20;
}

// Only the backend defines grantable keys. The navigation contributes all aliases and prerequisites.
function catalog(nav, backend, retired) {
  const links = new Map();
  for (const group of nav) {
    if (group.enabled === false || group.adminOnly) continue;
    for (const item of group.items || []) {
      // The report link was migrated, its old route still shares the channel permission.
      if (item.enabled === false || item.adminOnly || item.key === "youtubeAnalytics") continue;
      const key = item.module || group.module;
      if (!key || !Object.hasOwn(backend, key)) continue;
      if (!links.has(key)) links.set(key, {group:group.label, pages:[], needs:new Set()});
      const entry = links.get(key);
      if (item.label && !entry.pages.includes(item.label)) entry.pages.push(String(item.label));
      if (item.key === "youtubeChannelList" && !entry.pages.includes("全局素材池")) entry.pages.push("全局素材池");
      for (const dep of [group.module, ...(item.requiredModules || [])]) {
        if (dep && dep !== key && Object.hasOwn(backend, dep)) entry.needs.add(dep);
      }
    }
  }
  function mergeBackendPermissionModules(modules) {
    return Object.entries(backend).filter(([key]) => key !== "settings").map(([key, original]) => {
      const linked = modules.get(key);
      const inactive = retired.includes(key);
      const group = inactive ? "已下线" : legacy.has(key) || !linked ? "旧版与其他" : linked.group;
      const title = names[key] || original;
      const pages = linked?.pages || [];
      let info = pages.length > 1 || (pages.length && pages[0] !== title) ? pages.join("、") : "";
      if (key === "tt_accounts") info = "TikTok 账号授权、TikTok 手动发布共用此权限，限本人授权的账号。";
      if (key === "tt_promotion_channels") info = "查看频道画像和排期，添加频道、维护发布设置。";
      if (key === "tt_promotion_auto") info = "创建自动发布模板、安排排期并查看回执。";
      if (key === "tt_posts") info = "旧版接口，独立于新版频道管理和自动发布。" + info;
      if (key === "x_video_publish") info = "当前侧栏的 X 手动发布归属「X 账号与发布」。";
      if (inactive) info = "仅保留历史记录，可单独收回。";
      const alias = key.startsWith("fb_") ? "FB" : key.startsWith("tt_") ? "TT" : key.startsWith("youtube_") ? "YT" : "";
      // Descriptions often mention other modules to explain a distinction. Search only actual names.
      const aliases = pages.map(p=>p.replace(/TikTok/gi,"TT").replace(/Facebook/gi,"FB"));
      const index = [group, linked?.group, title, original, ...pages, alias, key, ...aliases].join(" ");
      return {key, group, title, info, index, inactive, needs:[...(linked?.needs || [])]};
    });
  }
  const modules = mergeBackendPermissionModules(links);
  return modules.sort((a,b) => sortGroup(a.group)-sortGroup(b.group) || a.group.localeCompare(b.group, "zh"));
}

function instant(value) {
  if (!value) return 0;
  const iso = String(value).replace(" ", "T");
  return Date.parse(iso + (/(Z|[+-]\d\d:?\d\d)$/i.test(iso) ? "" : "Z")) || 0;
}
function dateText(value) {
  const when = instant(value);
  return when ? new Date(when + 8 * 3600000).toISOString().slice(0,16).replace("T"," ") : "暂无记录";
}
function act(action, label, cls="", value="", attrs="") {
  return `<button type="button" data-act="${action}" data-val="${esc(value)}" class="ua-btn ${cls}" ${attrs}>${esc(label)}</button>`;
}
function search(key, label, value="") {
  return `<label class="ua-search"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/></svg>
    <input type="search" data-field="${key}" aria-label="${esc(label)}" placeholder="${esc(label)}" value="${esc(value)}" autocomplete="off"></label>`;
}
function tags(items, cls="") {
  return items.map(s => `<span class="ua-chip ${cls}">${esc(s)}</span>`).join("");
}
const defaults = () => ({tab:"all", text:"", feature:"", absent:false, recent:"all", sort:"last", page:1, size:20});

export function createDirectory(root, api, toast) {

  const $ = selector => root.querySelector(selector);
  const filter = defaults(), selected = new Set();
  let users = [], modules = [], presets = [], actor, byKey, byId, generation = 0;
  let editor, busy = false, visible = [], filtered = [], modal, pending, owner;
  const keys = u => modules.filter(m => u.permissions[m.key] === true).map(m => m.key);
  const titles = ks => ks.map(k => byKey.get(k)?.title || k);
  const fullName = u => `${u.name || u.en_name || "未命名"} · ${u.user_id}`;
  const userIndex = u => [u.name,u.en_name,u.user_id,u.tenant_key].join(" ");
  const configured = u => modules.some(m => !m.inactive && u.permissions[m.key]);
  const inTab = (u, tab) => tab === "all" || (roleAdmin(u) ? tab === "admin" :
    tab === "regular" || (tab === "yes" ? configured(u) : tab === "no" && !configured(u)));
  const allowed = (u,k) => roleAdmin(u) || !!u.permissions[k];
  const selectedUsers = () => users.filter(u => selected.has(u.user_id) && !roleAdmin(u));

  function hide() {
    generation++;
    root.removeAttribute("aria-busy");
    modal?.close();
    editor = pending = null;
    busy = false;
  }
  function reset() {
    hide();
    selected.clear();
    users = presets = modules = [];
    byKey = byId = actor = owner = null;
    visible = filtered = [];
    Object.assign(filter, defaults());
    root.replaceChildren();
  }
  async function refresh(auth) {
    if (!auth.user?.is_admin) return reset();
    const scope = JSON.stringify([auth.user.tenant_key, auth.user.user_id]);
    if (scope !== owner) reset();
    owner = scope;
    actor = auth.user;
    const scroll = $(".ua-tablebox")?.scrollTop || 0;
    const version = ++generation;
    root.setAttribute("aria-busy", "true");
    if (!users.length) root.textContent = "正在加载用户…";
    try {
      const [data, nav] = await Promise.all([
        api("/api/admin/users", {cache:"no-store"}), window.QuickNav.loadConfig()
      ]);
      if (version !== generation) return;
      if (!Array.isArray(data.items) || !data.modules || !Array.isArray(data.presets)) {
        throw Error("权限目录未加载完整，请刷新。");
      }
      users = data.items;
      modules = catalog(nav, data.modules, data.retired || []);
      presets = data.presets;
      byId = new Map(users.map(u => [u.user_id,u]));
      byKey = new Map(modules.map(m => [m.key,m]));
      if (!byKey.has(filter.feature)) filter.feature = "";
      for (const id of selected) if (byId.get(id)?.role !== "user") selected.delete(id);
      mount();
      $(".ua-tablebox").scrollTop = scroll;
    } catch (error) {
      if (version !== generation) return;
      root.textContent = "加载用户失败，请点击右上角刷新重试。";
      throw error;
    } finally {
      if (version === generation) root.removeAttribute("aria-busy");
    }
  }
  function mount() {
    root.innerHTML = `<div class="ua-panel">
      <div class="ua-top"><div class="ua-tabs"></div>
        <div class="ua-flex">${act("presets","权限方案","ua-outline")}${act("batch","批量配置","ua-primary")}</div></div>
      <div class="ua-tools">
        ${search("text","搜索姓名、用户 ID 或团队",filter.text)}
        ${act("lookup","按功能查人","ua-outline")}
        <select data-field="recent" aria-label="登录时间"><option value="all">全部登录时间</option>
          <option value="7">近 7 天登录</option><option value="30">近 30 天登录</option><option value="idle">30 天未登录</option></select>
        <select data-field="sort" aria-label="排序"><option value="last">最近登录优先</option><option value="first">最新加入优先</option>
          <option value="name">按姓名排序</option><option value="count">权限多的优先</option></select>
        ${act("reset","重置","ua-link")}
      </div>
      <div class="ua-notice" hidden></div><div class="ua-picked" hidden></div>
      <div class="ua-tablebox">
        <table aria-label="用户列表"><thead><tr><th><input data-field="pageCheck" type="checkbox" aria-label="选择本页普通用户" title="选择本页普通用户"></th>
        <th>用户 / ID</th><th>角色</th><th>已授权功能</th><th>最近登录 <small>北京时间</small></th><th>操作</th></tr></thead>
        <tbody></tbody></table>
      </div>
      <div class="ua-foot"></div>
      </div><dialog class="ua-modal" aria-labelledby="ua-title"></dialog>`;
    modal = $(".ua-modal");
    modal.oncancel = e => { e.preventDefault(); dismiss(); };
    $("[data-field=recent]").value = filter.recent;
    $("[data-field=sort]").value = filter.sort;
    redraw();
  }

  function row(u) {
    const id = esc(u.user_id), admin = roleAdmin(u);
    const enabled = modules.filter(m => !m.inactive && u.permissions[m.key]).map(m => m.title);
    const past = modules.some(m => m.inactive && u.permissions[m.key]);
    const label = u.name || u.en_name || "未命名";
    const summary = admin ? tags(["全部权限"],"ua-green") : enabled.length ?
      tags(enabled.slice(0,2)) + (enabled.length > 2 ? act("edit",`+${enabled.length-2}`,"ua-link",u.user_id) : "")
      : `<span class="ua-sub">未配置${past?" · 有历史授权":""}</span>`;
    return `<tr class="${selected.has(u.user_id)?"is-picked":""}">
      <td>${admin ? "" : `<input type="checkbox" aria-label="选择 ${esc(fullName(u))}" data-pick="${id}" ${selected.has(u.user_id)?"checked":""}>`}</td>
      <td><button type="button" class="ua-person" data-act="edit" data-val="${id}" title="${esc(userIndex(u))}">
        <span class="ua-avatar tone-${u.user_id.length ? u.user_id.codePointAt(u.user_id.length-1)%4 : 0}">${esc(Array.from(label)[0])}</span>
        <span><b>${esc(label)}${u.user_id===actor.user_id?"（我）":""}</b><small>${id}</small></span></button></td>
      <td><span class="${admin?"ua-admin":"ua-plain"}">${admin?"管理员":"普通用户"}</span></td>
      <td><div class="ua-tags" title="${esc(admin?"全部权限":enabled.join("、"))}">${summary}</div></td>
      <td><span class="ua-time">${dateText(u.last_login_at)}</span><small>登录 ${Number(u.login_count)||0} 次</small></td>
      <td>${act("edit",admin?"查看详情":"配置权限","ua-link",u.user_id)}</td></tr>`;
  }
  function redraw(top=false) {
    if (top) $(".ua-tablebox").scrollTop = 0;
    const cutoff = Date.now()-86400000*(filter.recent==="7" ? 7 : 30);
    const pool = users.filter(u => matches(userIndex(u), filter.text) &&
      (!filter.feature || allowed(u,filter.feature) !== filter.absent) &&
      (filter.recent==="all" || (instant(u.last_login_at)>=cutoff) !== (filter.recent==="idle")));
    const tabs = [["all","全部"],["regular","普通用户"],["yes","已配置"],["no","未配置"],["admin","管理员"]];
    $(".ua-tabs").innerHTML = tabs.map(([id,label]) => {
      const count = pool.filter(u => inTab(u,id)).length;
      return act("tab",`${label} ${count}`,id===filter.tab?"is-current":"",id,`aria-pressed="${id===filter.tab}"`);
    }).join("");
    const sorters = {
      name: (a,b) => String(a.name).localeCompare(b.name,"zh"),
      last: (a,b) => instant(b.last_login_at)-instant(a.last_login_at),
      first: (a,b) => instant(b.first_login_at)-instant(a.first_login_at),
      count: (a,b) => keys(b).length-keys(a).length
    };
    filtered = pool.filter(u => inTab(u,filter.tab)).sort(sorters[filter.sort]);
    const pages = Math.max(1,Math.ceil(filtered.length/filter.size));
    filter.page = Math.max(1,Math.min(filter.page,pages));
    const start = (filter.page-1)*filter.size;
    visible = filtered.slice(start,start+filter.size);
    $("tbody").innerHTML = visible.map(row).join("") || `<tr><td colspan="6" class="ua-empty">没有匹配的用户 ${act("reset","清除筛选","ua-link")}</td></tr>`;
    const ids = visible.filter(u => !roleAdmin(u)).map(u => u.user_id);
    const picked = ids.filter(id => selected.has(id)).length;
    const check = $("[data-field=pageCheck]");
    check.disabled = !ids.length;
    check.checked = picked>0 && picked===ids.length;
    check.indeterminate = picked>0 && picked<ids.length;
    const batch = $("[data-act=batch]");
    batch.disabled = !selected.size;
    batch.title = "先勾选普通用户，再批量配置";
    batch.textContent = selected.size ? `批量配置 (${selected.size})` : "批量配置";
    const note = $(".ua-notice");
    note.hidden = !filter.feature;
    note.innerHTML = !filter.feature ? "" :
      `<b>${esc(byKey.get(filter.feature).title)}</b> ${filter.absent?"未授权":"已授权（含管理员）"}
      ${act("invert",filter.absent?"查看已授权":"查看未授权","ua-link")}${act("clearFeature","取消筛选","ua-link")}`;
    const chosen = $(".ua-picked");
    chosen.hidden = !selected.size;
    const all = filtered.filter(u=>!roleAdmin(u));
    chosen.innerHTML = `已选 ${selected.size} 人${selected.size>picked?`，含本页外 ${selected.size-picked} 人`:""} ${act("clear","清空选择","ua-link")}
      ${check.checked && all.some(u=>!selected.has(u.user_id)) ? act("all",`选择全部匹配的普通用户 (${all.length})`,"ua-link"):""}
      ${act("batch","批量配置","ua-link")}`;
    $(".ua-foot").innerHTML = `<span role="status">共 ${filtered.length} 人</span>
      <select data-field="size" aria-label="每页人数">${[20,50,100].map(n=>`<option value="${n}" ${n===filter.size?"selected":""}>${n} 人 / 页</option>`).join("")}</select>
      ${act("prev","上一页","ua-outline","",filter.page===1?"disabled":"")} ${filter.page} / ${pages}
      ${act("next","下一页","ua-outline","",filter.page===pages?"disabled":"")}`;
  }

  function show(title, hint, body, footer="", wide=false) {
    modal.classList.toggle("ua-wide",wide);
    modal.innerHTML = `<div class="ua-dialogbar"><div><h3 id="ua-title">${esc(title)}</h3><div class="ua-sub">${esc(hint)}</div></div>
      ${act("close","×","ua-close","","aria-label='关闭'")}</div>
      <div class="ua-body">${body}</div>
      <div class="ua-error" role="alert" hidden></div>
      <div class="ua-bottom">${footer || act("close","关闭","ua-outline")}</div>`;
    if (!modal.open) modal.showModal();
    (modal.querySelector("[autofocus],input[type=search],input[type=text]") || modal.querySelector("[data-act=close]")).focus({preventScroll:true});
  }
  function message(text) {
    const box = $(".ua-error");
    box.hidden = !text;
    box.textContent = text || "";
  }
  function dismiss(force=false) {
    if (busy || (!force && editor?.patch.size && !window.confirm("放弃未保存的权限变更？"))) return;
    modal.close();
    editor = pending = null;
  }
  function groupList(list, render) {
    const groups = new Map();
    for (const m of list) {
      if (!groups.has(m.group)) groups.set(m.group,[]);
      groups.get(m.group).push(render(m));
    }
    return [...groups].map(([g,html]) => `<section><h4>${esc(g)}</h4>${html.join("")}</section>`).join("") ||
      '<p class="ua-empty">没有匹配项，试试功能名或平台名。</p>';
  }
  function featureLookup(q="") {
    const present = modules.filter(m => !m.inactive && matches(m.index,q));
    $(".ua-choices").innerHTML = groupList(present, m => {
      const count = users.filter(u=>allowed(u,m.key)).length;
      return `<button type="button" class="ua-choice" data-act="feature" data-val="${esc(m.key)}">
        <span>${esc(m.title)}<small>${esc(m.info)}</small></span><b>${count} 人 ›</b></button>`;
    });
  }

  // A missing patch entry always means "keep each person's current value".
  function desired(u,k) {
    return editor.patch.has(k) ? editor.patch.get(k) : !!u.permissions[k];
  }
  function plan() {
    return editor.targets.map(u => {
      const grant = [], revoke = [];
      for (const [k,value] of editor.patch) {
        if (value !== !!u.permissions[k]) (value ? grant : revoke).push(k);
      }
      return {user_id:u.user_id, role:u.role, expected:keys(u), grant, revoke};
    }).filter(e=>e.grant.length || e.revoke.length);
  }
  function setKey(key, on) {
    if (editor.targets.every(u=>!!u.permissions[key] === on)) editor.patch.delete(key);
    else editor.patch.set(key,on);
  }
  function start(targets, preset=false) {
    if (!targets.length) return;
    editor = {targets,preset,patch:new Map(),q:"",group:""};
    edit();
  }
  function edit() {
    pending = null;
    const {targets, q, preset} = editor;
    const single = !preset && targets.length===1, u = targets[0];
    const admin = single && roleAdmin(u);
    const title = preset ? "新建权限方案" : single ? `${u.name || u.en_name || u.user_id} · ${admin?"管理员":"普通用户"}` : `批量配置 · ${targets.length} 人`;
    const hint = preset ? "勾选要复用的权限，也可以参考现有方案或同事。保存方案不会改变用户权限。" : single ? `ID ${u.user_id}  ·  团队 ${u.tenant_key || "—"}  ·  首次登录 ${dateText(u.first_login_at)}` :
      "横线表示部分用户有权限。勾选为全部开通，取消勾选为全部收回，未修改的保持原样。";
    const role = single && u.user_id!==actor.user_id ?
      act("role",admin?"降为普通用户":"设为管理员","ua-link ua-caution") : "";
    if (admin) {
      show(title, hint, `<p class="ua-callout">管理员拥有全部权限，可配置其他成员。不能逐项修改权限。</p>
        <p>最近登录 ${dateText(u.last_login_at)}　共 ${Number(u.login_count)||0} 次</p>`,
        `${role}<span class="ua-grow"></span>${act("close","关闭","ua-outline")}`);
      return;
    }
    const team = single || preset ? "" : `<details class="ua-targets"><summary>查看所选 ${targets.length} 人</summary>${targets.map(t=>`<div>${esc(fullName(t))}</div>`).join("")}</details>`;
    const next = preset ? act("savePreset","下一步","ua-primary") : act("review","核对变更","ua-primary");
    show(title,hint,`${team}
      <div class="ua-edittools">${search("permission","搜索平台、页面或权限",q)}
      ${act("reuse","套用方案 / 参考同事","ua-outline")}${preset?"":act("savePreset","存为方案","ua-outline")}</div>
      <div class="ua-editor"><nav aria-label="权限分组"></nav><div class="ua-perms"></div></div>`,
      `${role}<div class="ua-grow ua-count" aria-live="polite"></div>${act("undoAll","重置更改","ua-link")}${next}`,true);
    permissionList();
  }
  function permissionList(keep=false) {
    const {q,group,targets,patch} = editor;
    const body = $(".ua-perms"), offset = keep ? body.scrollTop : 0;
    const available = modules.filter(m => !m.inactive || targets.some(u=>u.permissions[m.key]));
    const groups = [...new Set(available.map(m => m.group))];
    const any = m => targets.some(u=>desired(u,m.key));
    $(".ua-editor nav").innerHTML = [["","全部权限"],["*","已开通"],...groups.map(g=>[g,g])].map(([key,name]) =>
      act("group",name,group===key?"is-current":"",key,`aria-pressed="${group===key}"`)).join("");
    const visible = available.filter(m => matches(m.index,q) && (!group || (group==="*" ? any(m) || patch.has(m.key) : m.group===group)));
    body.innerHTML = groupList(visible, m => {
      const n = targets.filter(u=>desired(u,m.key)).length;
      const mixed = n && n<targets.length;
      const changed = patch.has(m.key);
      const label = targets.length>1 ? `<span class="ua-ratio">${n}/${targets.length} 人</span>` : "";
      const missing = m.needs.filter(k=>targets.some(u=>desired(u,m.key) && !desired(u,k)));
      const msg = missing.length ? `<small class="ua-warn">侧栏入口还需要${esc(titles(missing).join("、"))}，请按需勾选。</small>` : "";
      const control = m.inactive ?
        act(changed?"undo":"retire",changed?"撤销更改":"收回历史授权","ua-link ua-caution",m.key) :
        changed ? act("undo","还原","ua-link",m.key) : "";
      return `<div class="ua-perm ${changed?"is-changed":""}">
        <label><input type="checkbox" data-key="${esc(m.key)}" aria-label="${esc(m.title)}"
          ${n===targets.length?"checked":""} ${mixed?"data-mixed":""} ${m.inactive?"disabled":""}>
        <span>${esc(m.title)} ${label}${changed?tags([patch.get(m.key)?"新增":"收回"],patch.get(m.key)?"ua-green":"ua-red"):""}
        ${m.info?`<small>${esc(m.info)}</small>`:""}${msg}</span></label>${control}</div>`;
    });
    body.querySelectorAll("[data-mixed]").forEach(el=>el.indeterminate=true);
    body.scrollTop = offset;
    if (editor.preset) {
      $(".ua-count").textContent = "已选 " + patch.size + " 项";
      $("[data-act=savePreset]").disabled = $("[data-act=undoAll]").disabled = !patch.size;
      return;
    }
    const changes = plan();
    const add = changes.reduce((sum,e)=>sum+e.grant.length,0);
    const remove = changes.reduce((sum,e)=>sum+e.revoke.length,0);
    $(".ua-count").textContent = changes.length ? `${changes.length} 人 · 新增 ${add} 项 · 收回 ${remove} 项` : "未修改";
    $("[data-act=review]").disabled = !changes.length;
    $("[data-act=undoAll]").disabled = !changes.length;
  }

  function review(role=false) {
    if (editor.preset) return;
    const {targets} = editor, u=targets[0];
    const promote = !roleAdmin(u);
    const entries = role ? [{user_id:u.user_id,role:u.role,expected:keys(u),new_role:promote?"admin":"user"}] : plan();
    if (!entries.length) return;
    pending = {action:role?"role":"permissions",entries};
    const title = role ? (promote?"确认设为管理员":"确认降为普通用户") : `核对权限变更 · ${entries.length} 人`;
    const details = role ? `<div class="ua-review"><b>${esc(fullName(u))}</b><p class="ua-warn">${promote?
      "将获得全部功能及其他用户的权限管理权。":"将失去管理员权限，普通用户的模块权限将重置为空，需按需重新配置。"}</p></div>` :
      entries.map(e=>{
        const user = byId.get(e.user_id);
        const needs = modules.filter(m=>desired(user,m.key) && m.needs.some(k=>!desired(user,k)));
        return `<div class="ua-review"><b>${esc(fullName(user))}</b>
          ${e.grant.length?`<div class="ua-tags">新增 ${tags(titles(e.grant),"ua-green")}</div>`:""}
          ${e.revoke.length?`<div class="ua-tags">收回 ${tags(titles(e.revoke),"ua-red")}</div>`:""}
          ${needs.map(m=>`<small class="ua-warn">${esc(m.title)} 的侧栏入口还需要${esc(titles(m.needs.filter(k=>!desired(user,k))).join("、"))}</small>`).join("")}</div>`;
      }).join("");
    const unchanged = targets.length - entries.length;
    show(title, role?"角色变更将单独保存。":`以下变更会一起保存。${unchanged?`另有 ${unchanged} 人无变化。`:""}`, details,
      `${act("back","返回修改","ua-outline")} ${act("commit",role?"确认变更":`确认保存 (${entries.length} 人)`,role?"ua-danger":"ua-primary")}`);
  }

  const reusable = k => byKey.has(k) && !byKey.get(k).inactive;
  const combined = () => modules.filter(m=>!m.inactive && editor.targets.every(u=>desired(u,m.key))).map(m=>m.key);
  function presetList() {
    return presets.map(p=>{
      const valid = p.keys.every(reusable);
      const button = editor ? act("applyPreset","添加","ua-link",p.id,valid?"":"disabled") : act("removePreset","删除","ua-link ua-caution",p.id);
      return `<div class="ua-choice"><span>${esc(p.name)}
        <small>${esc(titles(p.keys).join("、"))}${valid?"":"（包含已失效的权限，请重新建方案）"}</small></span>${button}</div>`;
    }).join("") || `<p class="ua-sub">暂无方案。可新建方案，或在用户的「配置权限」中选择功能后，点击「存为方案」。</p>`;
  }
  function schemes() {
    show("共享权限方案","所有管理员均可使用。方案保存权限组合，不与用户绑定。",
      `<div class="ua-choices">${presetList()}</div>`,act("newPreset","新建方案","ua-primary"));
  }
  function colleagues(q) {
    const candidates = users.filter(u=>!roleAdmin(u) && !editor.targets.includes(u) &&
      keys(u).some(reusable) && matches(userIndex(u),q));
    $(".ua-colleagues").innerHTML = candidates.slice(0,30).map(u=>`<button type="button" class="ua-choice" data-act="copy" data-val="${esc(u.user_id)}">
      <span>${esc(fullName(u))}<small>${esc(titles(keys(u).filter(reusable)).join("、"))}</small></span><b>添加</b></button>`).join("") ||
      '<p class="ua-sub">没有匹配且已配置权限的其他普通用户。</p>';
    if(candidates.length>30) $(".ua-colleagues").insertAdjacentHTML("beforeend","<small>仅显示前 30 人，可搜索姓名或 ID 定位。</small>");
  }
  function addKeys(list) {
    for (const k of list.filter(reusable)) setKey(k,true);
    editor.group = editor.q = "";
    edit();
  }
  function savePreset() {
    const list = combined();
    if (!list.length) return message("请先选择至少一项可用权限。批量配置仅保存所选用户共同拥有的权限。");
    show("存为共享方案","保存当前选中的共同权限，所有管理员可见。不会修改任何用户。",
      `<input data-field="presetName" type="text" maxlength="40" placeholder="例如：TikTok 频道运营" aria-label="方案名称">
       <div class="ua-tags ua-space">${tags(titles(list))}</div>`,
      `${act("back","返回","ua-outline")}${act("createPreset","保存方案","ua-primary")}`);
  }

  async function submit(body) {
    if (!body || busy) return;
    busy = true;
    const version = generation;
    message("");
    modal.setAttribute("aria-busy","true");
    modal.querySelectorAll("button,input").forEach(el=>el.disabled=true);
    let result;
    try {
      result = await api("/api/admin/users/access", {
        method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)
      });
      if (version!==generation) return;
      if (body.action==="create_preset" || body.action==="delete_preset") {
        if (!result.preset) throw Error("未收到方案保存回执");
        if (body.action==="create_preset") {
          presets.unshift(result.preset);
          if (editor.preset) {
            editor = null;
            schemes();
            return;
          }
          edit();
          $(".ua-count").textContent = editor.patch.size ? "方案已保存 · 用户变更尚未提交" : "方案已保存";
        } else {
          presets = presets.filter(p=>p.id!==result.preset.id);
          schemes();
        }
        return;
      }
      if (result.updated !== body.entries.length) throw Error("未收到完整保存回执");
    } catch (error) {
      if (version!==generation) return;
      const invalid = body.action==="create_preset" && [400,409].includes(error.status);
      if (invalid) {
        modal.querySelectorAll("button,input").forEach(el=>el.disabled=false);
        message(error.message);
      } else {
        const reason = [400,403,409].includes(error.status) ? error.message : "未能确认保存结果，请刷新核对后再操作。";
        show("请重新核对",reason,`<p>刷新将读取最新的用户和方案，不会自动重新提交。</p>`,
          act("reload","刷新列表","ua-primary"));
      }
      return;
    } finally {
      if (version===generation) {
        busy = false;
        modal.removeAttribute("aria-busy");
      }
    }
    for (const u of editor.targets) selected.delete(u.user_id);
    dismiss(true);
    try {
      await refresh({user:actor});
      toast(body.action==="role" ? "角色已更新" : `已更新 ${result.updated} 人的权限`);
    } catch {
      toast("已保存，但刷新失败。请点击刷新查看最新权限。","error");
    }
  }

  root.addEventListener("input", e=>{
    const {field} = e.target.dataset, value=e.target.value;
    if (field==="text") { filter.text=value; filter.page=1; redraw(true); }
    if (field==="permission") { editor.q=value; editor.group=""; permissionList(); }
    if (field==="featureSearch") featureLookup(value);
    if (field==="colleague") colleagues(value);
  });
  root.addEventListener("change", e=>{
    const el=e.target, {field,pick,key}=el.dataset;
    if (field==="pageCheck") {
      for (const u of visible.filter(u=>!roleAdmin(u))) {
        if (el.checked) selected.add(u.user_id); else selected.delete(u.user_id);
      }
    } else if (pick) {
      if (el.checked) selected.add(pick); else selected.delete(pick);
    } else if (key) {
      setKey(key,el.checked);
      permissionList(true);
      Array.from(modal.querySelectorAll("[data-key]")).find(x=>x.dataset.key===key)?.focus({preventScroll:true});
      return;
    } else if (["sort","recent","size"].includes(field)) {
      filter[field] = field==="size" ? Number(el.value) : el.value;
      filter.page = 1;
    } else return;
    redraw(!pick && field!=="pageCheck");
  });
  root.addEventListener("click", e=>{
    const btn = e.target.closest("[data-act]");
    if (!btn || busy || root.hasAttribute("aria-busy")) return;
    const {act:action,val} = btn.dataset;
    switch(action) {
      case "reset": Object.assign(filter,defaults()); mount(); return;
      case "tab": filter.tab=val; filter.page=1; break;
      case "prev": filter.page--; break;
      case "next": filter.page++; break;
      case "clear": selected.clear(); break;
      case "all": filtered.filter(u=>!roleAdmin(u)).forEach(u=>selected.add(u.user_id)); break;
      case "lookup":
        show("按功能查人","人数包含拥有全部权限的管理员。选择功能后可切换已授权和未授权名单。",
          `${search("featureSearch","搜索平台、功能或页面名称")}<div class="ua-choices"></div>`);
        featureLookup(); return;
      case "feature":
        dismiss(); Object.assign(filter,defaults(),{feature:val}); mount(); return;
      case "invert": filter.absent=!filter.absent; filter.tab="all"; filter.page=1; break;
      case "clearFeature": filter.feature=""; filter.absent=false; filter.page=1; break;
      case "batch": start(selectedUsers()); return;
      case "edit": start([byId.get(val)]); return;
      case "close": dismiss(); return;
      case "back": edit(); return;
      case "role":
        if (!editor.patch.size || window.confirm("变更角色将放弃未保存的模块调整，继续吗？")) {
          editor.patch.clear(); review(true);
        }
        return;
      case "group": editor.q=""; editor.group=val; $("[data-field=permission]").value=""; permissionList(); return;
      case "undo": editor.patch.delete(val); permissionList(true); return;
      case "retire": setKey(val,false); permissionList(true); return;
      case "undoAll": editor.patch.clear(); permissionList(true); return;
      case "review": review(); return;
      case "commit": submit(pending); return;
      case "presets": schemes(); return;
      // A standalone template starts from a blank set, without any target user ID.
      case "newPreset": start([{permissions:{}}],true); return;
      case "reuse":
        show("套用方案 / 参考同事","只补充权限，保留已有授权。不会复制角色，核对并确认后才会生效。",
          `<h4>共享方案</h4>${presetList()}<h4>参考普通用户</h4>${search("colleague","搜索同事姓名或 ID")}
          <div class="ua-colleagues"></div>`,act("back","返回配置","ua-outline"));
        colleagues(""); return;
      case "copy": addKeys(keys(byId.get(val))); return;
      case "applyPreset": addKeys(presets.find(p=>String(p.id)===val).keys); return;
      case "savePreset": savePreset(); return;
      case "createPreset": submit({action:"create_preset",name:$("[data-field=presetName]").value.trim(),keys:combined()}); return;
      case "removePreset":
        if (window.confirm(`删除共享方案「${presets.find(p=>String(p.id)===val).name}」？已授予的用户权限会保留。`))
          submit({action:"delete_preset",id:Number(val)});
        return;
      case "reload": dismiss(true); refresh({user:actor}).catch(error=>toast(error.message,"error")); return;
      default: return;
    }
    redraw(!["clear","all"].includes(action));
  });
  return {refresh,hide,reset};
}
