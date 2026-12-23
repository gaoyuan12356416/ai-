(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const api = "/api/admin/navigation-layout";
  const engine = QuickNav.editor;
  const clone = data => JSON.parse(JSON.stringify(data));
  const equal = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const esc = text => String(text ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#39;");
  const icons = {
    undo: "M9 4 4 9l5 5M4 9h10a6 6 0 0 1 0 12h-2",
    redo: "M15 4l5 5-5 5m5-5H10a6 6 0 0 0 0 12h2",
    up: "m6 15 6-6 6 6", down: "m6 9 6 6 6-6",
    edit: "M5 15 16 4l4 4L9 19l-5 1Zm9-9 4 4",
    search: "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6",
    close: "m6 6 12 12M6 18 18 6",
    grip: "M9 5h.1M15 5h.1M9 12h.1M15 12h.1M9 19h.1M15 19h.1",
  };
  function icon(name) {
    return `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" aria-hidden="true" stroke="currentColor" stroke-width="${name === 'grip' ? 3.5 : 1.8}" stroke-linecap="round" stroke-linejoin="round"><path d="${icons[name]}"/></svg>`;
  }
  function action(type, label, glyph, disabled = false) {
    return `<button type="button" class="icon" data-do="${type}" aria-label="${esc(label)}" title="${esc(label)}" ${disabled ? "disabled" : ""}>${icon(glyph)}</button>`;
  }
  const tag = (text, color = "") => `<span class="tag ${color}">${esc(text)}</span>`;
  const time = value => value ? new Date(value).toLocaleString("zh-CN", {hour12: false, timeZone: "Asia/Shanghai"}) : "";
  const newKey = prefix => prefix + "_" + crypto.randomUUID().replaceAll("-", "");
  const groupKeys = data => data.groups.flatMap(g => g.items.map(i => i.key));
  const state = {
    auth: null, catalog: [], features: new Map(), modules: [], snapshot: null,
    draft: null, baseline: null, selected: "", mode: "group", query: "", added: new Set(),
    undo: [], redo: [], busy: false,
  };
  const changed = () => !!state.draft && !equal(state.draft, state.baseline);
  const group = key => state.draft.groups.find(g => g.key === key);
  const owner = key => state.draft.groups.find(g => g.items.some(i => i.key === key));
  const source = item => state.features.get(item.key);
  const title = item => item.label ?? source(item)?.label ?? item.key;
  const desc = item => item.description ?? source(item)?.description ?? "";
  const address = item => item.custom ? item.href : source(item)?.href || "";
  const absent = item => !item.custom && !source(item);
  const hidden = (g, i) => g.hidden || i.hidden || absent(i);
  let toastTimer;
  function notify(text) {
    $("toast").textContent = text;
    $("toast").hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { $("toast").hidden = true; }, 3100);
  }
  function warning(text = "") {
    $("problem").textContent = text;
    $("problem").hidden = !text;
  }
  async function request(url, payload) {
    const response = await fetch(url, {
      cache: "no-store", credentials: "same-origin",
      ...(payload ? {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)} : {}),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw Object.assign(new Error(data.error || `请求失败（${response.status}）`), {status: response.status});
    if (url.startsWith(api) && (!Number.isInteger(data.version) || !(data.layout === null || Array.isArray(data.layout?.groups)))) {
      throw new Error("未能确认服务器上的配置版本");
    }
    return data;
  }
  function select(key) {
    state.selected = key;
    state.query = $("search").value = "";
    state.mode = "group";
  }
  function mutate(fn) {
    if (state.busy) return;
    const last = clone(state.draft);
    fn();
    if (!equal(last, state.draft)) {
      state.undo.push(last);
      if (state.undo.length > 100) state.undo.shift();
      state.redo = [];
    }
    render();
  }
  function undo(from, to) {
    if (!from.length || state.busy) return;
    to.push(state.draft);
    state.draft = from.pop();
    render();
  }
  function move(key, groupKey, beforeKey, isGroup = false) {
    const parent = isGroup ? null : owner(key);
    const from = isGroup ? state.draft.groups : parent?.items;
    const to = isGroup ? from : group(groupKey)?.items;
    if (!from || !to || key === beforeKey) return;
    const pos = from.findIndex(i => i.key === key);
    if (pos < 0) return;
    mutate(() => {
      const [entry] = from.splice(pos, 1);
      const idx = to.findIndex(i => i.key === beforeKey);
      to.splice(idx < 0 ? to.length : idx, 0, entry);
      if (from !== to) select(groupKey);
    });
    if (from !== to) notify("已移至「" + group(groupKey).label + "」");
  }
  function step(g, item, amount) {
    const list = item ? g.items : state.draft.groups;
    const i = list.indexOf(item || g);
    if (i + amount < 0 || i + amount >= list.length) return;
    move((item || g).key, g.key, list[i + (amount > 0 ? 2 : -1)]?.key, !item);
  }
  function choices(selected, skip = "") {
    return state.draft.groups.filter(g => g.key !== skip).map(g =>
      `<option value="${esc(g.key)}" ${g.key === selected ? "selected" : ""}>${esc(g.label)}${g.hidden ? "（隐藏）" : ""}</option>`).join("");
  }
  const grip = `<span class="grip" title="拖动排序或移动到其他分组" draggable="true">${icon("grip")}</span>`;
  function arrows(list, entry) {
    return `<span class="sort">${action("up","上移","up",list[0] === entry)}${action("down","下移","down",list.at(-1) === entry)}</span>`;
  }
  function drawGroups() {
    const groups = state.draft.groups;
    $("groupCount").textContent = "分组 · " + groups.length;
    $("groups").innerHTML = groups.map(g => {
      const active = !state.query && state.mode === "group" && g.key === state.selected;
      return `<div class="group ${active ? 'selected' : ''} ${g.hidden ? 'dim' : ''}" data-group="${esc(g.key)}">
        ${grip}<button type="button" data-do="select" class="bare" aria-pressed="${active}">${esc(g.label)}</button>
        ${g.hidden ? tag("隐藏") : ""}<span class="num">${g.items.length}</span>${arrows(groups,g)}
      </div>`;
    }).join("");
    $("mobileGroups").innerHTML = (!groups.length ? '<option>暂无分组</option>' :
      (state.mode !== "group" || state.query ? '<option value="">选择分组</option>' : "") +
      choices(state.mode === "group" && !state.query ? state.selected : ""));
  }
  function drawRow(g, i, filtered) {
    const unavailable = absent(i);
    const meta = [filtered && tag(g.label,"blue"), state.added.has(i.key) && tag("新增","blue"),
      i.custom && tag("自建"), (g.adminOnly || i.adminOnly || source(i)?.sourceAdminOnly) && tag("仅管理员"),
      unavailable ? tag("暂不可用","amber") : g.hidden ? tag("分组已隐藏","amber") : i.hidden && tag("已隐藏")].filter(Boolean).join("");
    const on = !i.hidden;
    return `<div class="row ${hidden(g,i) ? "dim" : ""}" data-entry="${esc(i.key)}" data-group="${esc(g.key)}">
      ${filtered ? "" : grip}
      <div class="rowmain">
        <div class="line"><button type="button" class="bare" data-do="edit">${esc(title(i))}</button>${meta}</div>
        <p>${esc(unavailable ? "保留此位置，功能恢复后沿用你的设置" : desc(i) || address(i))}</p>
      </div>
      <div class="rowops">
        ${filtered ? "" : arrows(g.items,i)}
        <select data-move="${esc(i.key)}" aria-label="移动${esc(title(i))}到其他分组" title="移动至其他分组">${choices(g.key)}</select>
        <button type="button" class="text edit" data-do="edit">编辑</button>
        <button type="button" class="switch" role="switch" data-do="visibility" aria-checked="${on}" aria-label="显示${esc(title(i))}" title="${g.hidden ? '分组已隐藏，可单独设置恢复时的显示状态' : on ? '点击隐藏' : '点击显示'}"></button>
      </div></div>`;
  }
  function render() {
    const groups = state.draft.groups;
    if (!group(state.selected)) state.selected = groups[0]?.key || "";
    const entries = groups.flatMap(g => g.items.map(i => ({g, i})));
    const filters = [["all","全部功能",entries.length],["hidden","已隐藏",entries.filter(({g,i})=>hidden(g,i)).length]];
    if (state.added.size) filters.push(["added","新功能",state.added.size]);
    $("filters").innerHTML = filters.map(([mode,label,n]) =>
      `<button type="button" data-do="filter" data-mode="${mode}" aria-pressed="${state.mode === mode}">${label} ${n}</button>`).join("");
    const pending = changed();
    $("status").classList.toggle("dirty",pending);
    const snap = state.snapshot;
    $("status").textContent = state.busy ? "正在处理…" : pending ? "有未保存的修改" :
      snap.version ? `已保存 · 版本 ${snap.version}` : "当前使用默认布局";
    $("status").title = time(snap.updatedAt);
    $("undo").disabled = !state.undo.length || state.busy;
    $("redo").disabled = !state.redo.length || state.busy;
    $("save").disabled = state.busy || (!pending && !state.added.size);
    $("workspace").inert = state.busy;
    for (const id of ["preview","history","reload"]) $(id).disabled = state.busy;
    drawGroups();
    const active = group(state.selected);
    const filtered = !!state.query || state.mode !== "group";
    const tokens = state.query.split(/\s+/);
    const matches = entries.filter(({g,i}) => {
      if (!filtered) return g === active;
      if (state.mode === "hidden" && !hidden(g,i)) return false;
      if (state.mode === "added" && !state.added.has(i.key)) return false;
      const haystack = [g.label, title(i), desc(i), address(i), i.key, source(i)?.label].join(" ").toLowerCase();
      return tokens.every(word => haystack.includes(word));
    });
    const heading = state.query ? "搜索结果" : filtered ? filters.find(([m]) => m === state.mode)?.[1] : active?.label;
    $("itemHead").innerHTML = `<div><div class="line"><h2>${esc(heading || "功能入口")}</h2>
        <span class="muted">${matches.length} 项</span>
        ${!filtered && active ? action("edit-group","编辑分组","edit") : ""}
      </div>${!filtered && active?.hidden ? '<p>此分组已隐藏。编辑分组可以恢复显示。</p>' : ""}</div>
      <div class="item-toolbar">
        ${filtered ? '<button data-do="reset">返回分组</button>' : ""}
        ${active ? '<button data-do="add-item">＋ 新增链接</button>' : ""}
      </div>`;
    $("items").innerHTML = matches.map(({g,i}) => drawRow(g,i,filtered)).join("") ||
      `<div class="empty">${filtered ? "没有符合条件的功能" : active ? "分组内还没有功能，可以从其他分组拖入或移动到这里。" : "请先新建分组"}</div>`;
  }


  const modal = $("modal");
  function dialog(titleText, body, confirmText = "", extra = "") {
    modal.innerHTML = `<form id="details">
      <div class="dialog-head"><h2 id="modalTitle">${esc(titleText)}</h2>${action("close","关闭","close")}</div>
      <div class="dialog-body">${body}<div class="warning" role="alert" id="invalid" hidden></div></div>
      <div class="dialog-actions">${extra}<button type="button" data-do="close">${confirmText ? "取消" : "关闭"}</button>
      ${confirmText ? `<button class="primary" type="submit">${confirmText}</button>` : ""}</div></form>`;
    if (!modal.open) modal.showModal();
    modal.scrollTop = 0;
    $("details").onsubmit = e => e.preventDefault();
    modal.querySelector('input:not([readonly]),select')?.focus();
  }
  function invalid(text) {
    $("invalid").hidden = false;
    $("invalid").textContent = text;
    $("invalid").scrollIntoView({block:"nearest"});
  }
  const input = (label, name, value, attrs = "") => `<label class="field">${label}<input name="${name}" value="${esc(value)}" ${attrs}></label>`;
  const selectField = (label, name, html) => `<label class="field">${label}<select name="${name}">${html}</select></label>`;
  const checkbox = (label, name, checked) => `<label class="line"><input type="checkbox" name="${name}" ${checked ? "checked" : ""}>${label}</label>`;
  function visibilityFields(entry) {
    const perms = new Map(state.modules);
    if (entry.module && !perms.has(entry.module)) perms.set(entry.module,entry.module);
    const choices = [...perms].map(([key, text]) =>
      `<option value="${esc(key)}" ${entry.module === key ? "selected" : ""}>${esc(text)}${text === key ? "" : " · " + esc(key)}</option>`).join("");
    return checkbox("在侧栏显示", "show", !entry.hidden) +
      checkbox("仅管理员可见", "admin", entry.adminOnly) +
      selectField("额外显示条件", "module", '<option value="">不额外限制</option>' + choices) +
      '<p class="hint">隐藏只影响菜单。额外条件只能缩小显示范围，不会给用户增加权限。</p>';
  }
  function applyFields(entry, data) {
    entry.label = data.get("label").trim();
    if (data.has("show")) delete entry.hidden; else entry.hidden = true;
    if (data.has("admin")) entry.adminOnly = true; else delete entry.adminOnly;
    if (data.get("module")) entry.module = data.get("module"); else delete entry.module;
  }
  function editGroup(existing) {
    const g = existing || {key:newKey("group"),label:"",items:[]};
    const list = state.draft.groups;
    const sorted = existing ? list : [...list,g];
    const positions = sorted.map((other, idx) =>
      `<option value="${idx}" ${other === g ? "selected" : ""}>第 ${idx+1} 位${other === g ? "" : " · 当前为 " + esc(other.label)}</option>`).join("");
    dialog(existing ? "编辑分组" : "新建分组", input("分组名称","label",g.label,'required maxlength="160" placeholder="例如：内容审核"') +
      selectField("排列位置","position",positions) + visibilityFields(g) +
      (existing && g.items.length ? '<p class="hint">如需删除分组，请先将组内功能移到其他分组，也可以直接隐藏整组。</p>' : ""),
      existing ? "应用修改" : "创建分组",
      existing && !g.items.length ? '<button type="button" id="remove" class="danger">删除空组</button>' : "");
    if ($("remove")) $("remove").onclick = () => {
      mutate(()=>list.splice(list.indexOf(g),1));
      modal.close();
    };
    $("details").onsubmit = e => {
      e.preventDefault();
      const data = new FormData(e.target);
      if (!data.get("label").trim()) return invalid("请填写分组名称");
      mutate(() => {
        applyFields(g,data);
        if (existing) list.splice(list.indexOf(g),1);
        list.splice(Number(data.get("position")),0,g);
        select(g.key);
      });
      modal.close();
    };
  }
  function editItem(existing) {
    const item = existing || {key:newKey("custom"),custom:true,label:"",href:"",adminOnly:true};
    const g = existing ? owner(item.key) : group(state.selected);
    const fixed = source(item);
    const descLabel = fixed?.sourceAdminOnly ? "仅管理员" : fixed?.sourceModules?.map(k=>state.modules.get(k)||k).join("、") || "按原有授权";
    const href = item.custom ? input("链接地址","href",item.href,'maxlength="4096" placeholder="/reports.html 或 https://…" required') :
      input("内置地址 · 随功能版本更新","href",address(item),"readonly") + `<div class="hint">原有权限要求　${esc(descLabel)}</div>`;
    dialog(!existing ? "新增链接" : "编辑功能",input("名称","label",title(item),'required maxlength="160"') +
      selectField("所属分组","group",choices(g.key)) + href +
      `<label class="field">菜单说明<textarea name="description" rows="2" maxlength="2000" placeholder="会显示在功能名称下方">${esc(desc(item))}</textarea></label>` +
      visibilityFields(item), existing ? "应用修改" : "添加链接", existing && item.custom ? '<button type="button" id="remove" class="danger">删除链接</button>' : "");
    if ($("remove")) $("remove").onclick = () => {
      mutate(()=>g.items.splice(g.items.indexOf(item),1));
      modal.close();
    };
    $("details").onsubmit = e => {
      e.preventDefault();
      const data = new FormData(e.target);
      const target = group(data.get("group"));
      const href = data.get("href").trim();
      const description = data.get("description").trim();
      if (!data.get("label").trim()) return invalid("请填写名称");
      if (item.custom && !engine.validCustomLink(href)) return invalid("请填写有效的站内路径或 HTTP、HTTPS 链接。已下线的功能不能添加。");
      if (item.custom && [...state.features.values()].some(f => new URL(f.href,location.origin).href === new URL(href, location.origin).href)) {
        return invalid("已有相同地址的内置功能，请搜索该功能并移动或恢复显示。");
      }
      mutate(() => {
        applyFields(item,data);
        if (item.custom) item.href = href;
        if (fixed?.label === item.label || (absent(item) && item.label === item.key)) delete item.label;
        if ((!item.custom && fixed && description === (fixed.description || "")) || (absent(item) && !description && item.description == null)) delete item.description;
        else item.description = description;
        if (target !== g) g.items.splice(g.items.indexOf(item),1);
        if (!existing || target !== g) {
          target.items.push(item);
          select(target.key);
        }
      });
      modal.close();
    };
  }

  function preview(layout, version) {
    const past = version !== undefined;
    dialog(past ? version ? "预览版本 " + version : "预览默认布局" : "预览侧栏",
      '<p>按当前管理员视角预览。可展开各组查看，点击功能不会跳转。</p><div id="sample" class="nav"></div>',
      past ? "载入到草稿" : "",past ? '<button type="button" id="back">返回历史</button>' : "");
    const sample = $("sample");
    engine.preview(sample, state.auth,layout, "navigation");
    if (!sample.querySelector(".nav-item")) sample.textContent = "当前没有显示的入口";
    if (!past) return;
    $("back").onclick = historyList;
    $("details").onsubmit = event => {
      event.preventDefault();
      mutate(() => { state.draft = clone(layout); select(layout.groups[0]?.key || ""); });
      modal.close();
      notify("已载入草稿，保存后才会生效");
    };
  }
  async function historyList() {
    dialog("版本历史","<p>正在加载…</p>");
    try {
      const data = await request(api);
      if (!modal.open) return;
      const rows = [...data.history, {version:0,author:"系统默认"}];
      dialog("版本历史",'<p>可预览最近 20 次保存。载入后仍可编辑，保存时会产生新版本。</p>' +
        rows.map(r => `<div class="line version"><div><strong>${r.version ? "版本 " + r.version : "默认布局"}</strong> ${r.version === data.version ? tag("当前","blue") : ""}
          <p>${esc(time(r.updatedAt))}　${esc(r.author)}</p></div>
          <button type="button" data-version="${r.version}">查看</button></div>`).join(""));
    } catch (e) { if (modal.open) invalid(e.message); }
  }
  modal.onclick = async e => {
    const button = e.target.closest("button");
    if (!button) return;
    if (button.dataset.do === "close") modal.close();
    if (button.dataset.version !== undefined) {
      button.disabled = true;
      try {
        const data = await request(api + "?version=" + button.dataset.version);
        if (button.isConnected && modal.open) preview(engine.mergeLayout(state.catalog,data.layout), data.version);
      } catch (error) { if (button.isConnected) invalid(error.message); }
      finally { button.disabled = false; }
    }
  };

  $("workspace").onclick = e => {
    const btn = e.target.closest("[data-do]");
    if (!btn || state.busy) return;
    const g = group(btn.closest("[data-group]")?.dataset.group || state.selected);
    const i = g?.items.find(i => i.key === btn.closest("[data-entry]")?.dataset.entry);
    switch (btn.dataset.do) {
      case "select": select(g.key); render(); break;
      case "filter":
        state.mode = state.mode === btn.dataset.mode ? "group" : btn.dataset.mode;
        render(); break;
      case "reset": select(state.selected); render(); break;
      case "visibility": mutate(() => { if (i.hidden) delete i.hidden; else i.hidden = true; }); break;
      case "edit": editItem(i); break;
      case "edit-group": editGroup(g); break;
      case "add-item": editItem(); break;
      case "up": case "down": step(g,i,btn.dataset.do === "up" ? -1 : 1); break;
    }
  };
  $("workspace").onchange = event => {
    const key = event.target.dataset.move;
    if (key) move(key, event.target.value);
  };
  $("addGroup").onclick = () => editGroup();
  $("mobileGroups").onchange = e => { if (e.target.value) { select(e.target.value); render(); } };
  $("search").oninput = e => { state.query = e.target.value.trim().toLowerCase(); render(); };
  $("undo").onclick = () => undo(state.undo, state.redo);
  $("redo").onclick = () => undo(state.redo, state.undo);
  $("history").onclick = historyList;
  $("preview").onclick = () => preview(state.draft);

  let dragging, drop;
  function cleanDrag() {
    $("workspace").querySelectorAll(".drop-into,.drop-before,.drop-after,.dragging").forEach(n => n.classList.remove("drop-into","drop-before","drop-after","dragging"));
    dragging = drop = null;
  }
  $("workspace").ondragstart = e => {
    const node = e.target.closest(".grip")?.closest("[data-group]");
    if (!node) return e.preventDefault();
    dragging = {node, group:node.dataset.group, entry:node.dataset.entry};
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain",dragging.entry || dragging.group);
    node.classList.add("dragging");
  };
  $("workspace").ondragover = e => {
    if (!dragging) return;
    drop?.node.classList.remove("drop-before","drop-after","drop-into");
    drop = null;
    const node = e.target.closest("[data-group]");
    if (!node || node === dragging.node || (!dragging.entry && node.dataset.entry)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    if (dragging.entry && !node.dataset.entry) {
      drop = {node,group:node.dataset.group};
      node.classList.add("drop-into");
      return;
    }
    const bounds = node.getBoundingClientRect();
    const after = e.clientY > bounds.y + bounds.height / 2;
    const anchor = after ? node.nextElementSibling : node;
    drop = {node, group:node.dataset.group, before:dragging.entry ? anchor?.dataset.entry : anchor?.dataset.group};
    node.classList.add(after ? "drop-after" : "drop-before");
  };
  $("workspace").ondrop = event => {
    if (!dragging || !drop) return;
    event.preventDefault();
    const from = dragging, dest = drop;
    cleanDrag();
    move(from.entry || from.group, dest.group, dest.before, !from.entry);
  };
  $("workspace").ondragend = cleanDrag;


  async function accept(snapshot) {
    const merged = engine.mergeLayout(state.catalog,snapshot.layout);
    const savedKeys = snapshot.layout ? new Set(groupKeys(snapshot.layout)) : null;
    state.added = new Set(savedKeys ? groupKeys(merged).filter(key => !savedKeys.has(key)) : []);
    state.snapshot = snapshot;
    state.baseline = clone(merged);
    state.draft = merged;
    state.undo = [];
    state.redo = [];
    if (!group(state.selected)) select(merged.groups[0]?.key || "");
    if (state.mode === "added" && !state.added.size) select(state.selected);
    engine.rememberLayout(state.auth,{version:snapshot.version,layout:snapshot.layout});
    $("gate").hidden = true;
    $("editor").hidden = false;
    render();
    await QuickNav.render({container:"#quickNav",auth:state.auth,activeKey:"navigation"});
  }
  async function reload() {
    if (state.busy || (changed() && !confirm("重新载入会丢弃未保存的调整，继续吗？"))) return;
    state.busy = true;
    warning();
    if (state.draft) render();
    try {
      const [catalog, snapshot] = await Promise.all([engine.catalog(state.auth), request(api)]);
      state.catalog = catalog;
      state.features = new Map(catalog.flatMap(g => g.items.map(i => [i.key,i])));
      state.modules = new Map();
      for (const item of state.features.values()) {
        for (const key of item.sourceModules) if (!state.modules.has(key)) {
          const label = state.auth.modules?.[key];
          state.modules.set(key, typeof label === "string" ? label : (label?.label || key));
        }
      }
      await accept(snapshot);
    } catch (error) {
      if (!state.draft) {
        gate(error.message);
        await QuickNav.render({container:"#quickNav",auth:state.auth,activeKey:"navigation"});
      }
      else warning(error.message + "。已保留当前草稿。");
    } finally {
      state.busy = false;
      if (state.draft) render();
    }
  }
  $("reload").onclick = reload;
  $("save").onclick = async () => {
    if (state.busy || (!changed() && !state.added.size)) return;
    state.busy = true;
    warning();
    render();
    const payload = {baseVersion:state.snapshot.version, layout:clone(state.draft)};
    try {
      let snapshot;
      try {
        snapshot = await request(api,payload);
      } catch (error) {
        if (error.status && error.status < 500) throw error;
        // Only read back after an ambiguous write. Never replay an old version.
        const current = await request(api).catch(()=>null);
        if (!current || current.version !== payload.baseVersion + 1 || !sameLayout(current.layout,payload.layout)) {
          throw new Error("未能确认保存结果，草稿已保留。请查看版本历史核对");
        }
        snapshot = current;
      }
      await accept(snapshot);
      notify("导航已保存。其他页面刷新后生效");
    } catch (error) {
      warning(error.status === 409 ? "其他管理员或窗口已更新导航，本次没有覆盖。请查看版本历史，确认后重新载入。当前草稿仍保留。" : error.message);
    } finally {
      state.busy = false;
      render();
    }
  };
  function sameLayout(a,b) {
    const normalize = v => Array.isArray(v) ? v.map(normalize) :
      v && typeof v === "object" ? Object.fromEntries(Object.keys(v).sort().map(k=>[k,normalize(v[k])])) : v;
    return equal(normalize(a),normalize(b));
  }
  function gate(message, retry=true) {
    $("gate").hidden = false;
    $("gate").innerHTML = `<p>${esc(message)}</p>${retry ? '<button type="button" id="retry">重新加载</button>' : ''}`;
    if ($("retry")) $("retry").onclick = () => location.reload();
  }
  window.addEventListener("beforeunload", e => {
    if (changed()) { e.preventDefault(); e.returnValue = ""; }
  });
  window.addEventListener("keydown", e => {
    if (e.key === "Escape" && !modal.open) drawer(false);
    if (modal.open || !state.draft || e.target.matches("input,select,textarea") || !(e.ctrlKey || e.metaKey)) return;
    if (e.key.toLowerCase() === "z") {
      e.preventDefault();
      (e.shiftKey ? $("redo") : $("undo")).click();
    }
    if (e.key.toLowerCase() === "s") { e.preventDefault(); $("save").click(); }
  });
  function drawer(open) {
    $("sidebar").classList.toggle("open",open);
    $("menu").setAttribute("aria-expanded",String(open));
    $("mask").hidden = !open;
  }
  $("menu").onclick = () => drawer(true);
  $("mask").onclick = () => drawer(false);
  $("undo").innerHTML = icon("undo");
  $("redo").innerHTML = icon("redo");
  $("magnify").innerHTML = icon("search");
  async function boot() {
    try {
      const auth = await request("/api/ui/topbar");
      state.auth = auth;
      UiTopbar.render({auth, userCard:"#userCard", authButton:"#authButton"});
      $("authButton").onclick = () => {
        if (changed() && !confirm("退出登录会丢弃当前草稿，确认退出吗？")) return;
        state.draft = null;
        UiTopbar.handleAuthAction({auth});
      };
      if (!auth.authenticated || !auth.user?.is_admin) {
        await QuickNav.render({container:"#quickNav",auth,activeKey:"navigation"});
        gate(auth.authenticated ? "只有管理员可以维护全员导航。" : "请先登录后台，再管理导航。",false);
        return;
      }
      await reload();
    } catch (error) { gate(error.message); }
  }
  boot();
})();
