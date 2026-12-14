(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  const fmt = x => x == null ? "—" : Number(x).toLocaleString("zh-CN");
  const rate = (a, b) => b ? (a * 100 / b).toFixed(1) + "%" : "—";
  const mins = x => x == null ? "—" : (x / 60).toFixed(1) + " 分钟";
  const stale = row => !row?.checked || !(Date.now() - Date.parse(row.checked) < 12 * 60000);
  const stamp = row => row.checked.slice(5, 16).replace("T", " ");
  async function get(name) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch("/api/ai-workbench/" + name, {credentials:"same-origin", cache:"no-store", signal:controller.signal});
      if (!response.ok) throw Object.assign(new Error("暂时无法核实"), {status:response.status});
      return await response.json();
    } finally { clearTimeout(timeout); }
  }
  function linkFor(key, title, query) {
    const original = document.querySelector('#quickNav [data-quick-nav-key="' + key + '"]');
    if (!original) return null;
    const url = new URL(original.href, location.href);
    if (url.origin !== location.origin) return null;
    if (query) Object.entries(query).forEach(([k,v]) => url.searchParams.set(k, v));
    const a = el("a", title, "ao-link");
    a.href = url.href;
    return a;
  }
  function shortcuts(root) {
    const wrap = el("div", null, "ao-shortcuts");
    const input = el("input");
    input.type = "search";
    input.placeholder = "搜索已授权功能";
    input.setAttribute("aria-label", input.placeholder);
    const list = el("div", null, "ao-links");
    const render = () => {
      const q = input.value.trim().toLowerCase();
      const items = [...document.querySelectorAll("#quickNav a[data-quick-nav-key]")];
      const keys = ["ttPromotionAuto","fbAutoPublishRuns","xAccountList","youtubeAutoPublish","screenshots","socialAnalytics"];
      const visible = q ? items.filter(a => (a.innerText + a.textContent + a.dataset.quickNavKey).toLowerCase().includes(q))
                        : keys.map(k => items.find(a => a.dataset.quickNavKey === k)).filter(Boolean);
      list.replaceChildren();
      visible.forEach(a => {
        const copy = linkFor(a.dataset.quickNavKey, a.querySelector("strong")?.textContent || a.textContent);
        if (copy) list.append(copy);
      });
      if (q && !list.children.length) list.append(el("span","未找到对应入口"));
    };
    input.oninput = render;
    input.onkeydown = event => {
      if (event.key === "Enter") list.querySelector("a")?.click();
      if (event.key === "Escape") { input.value = ""; render(); }
    };
    wrap.append(input, list);
    root.append(wrap);
    render();
  }
  function draw(panel, data, period) {
    const showHolds = panel.querySelector("[data-holds]")?.open;
    const previousScroll = panel.querySelector("[data-hold-list]")?.scrollTop || 0;
    panel.replaceChildren();
    const w = data.tt?.[period], f = data.fb?.week, s = data.sync, m = data.main, x = data.x;
    const grid = el("div",null,"ao-grid");
    const dates = data.weekStart.slice(5) + " 至 " + data.weekEnd.slice(5);
    function card(label, value, suffix, note, key, action, warn, params) {
      const item = el("article",null,"ao-card" + (warn ? " ao-attention" : ""));
      const head = el("div",null,"ao-head");
      head.append(el("h3",label));
      const link = linkFor(key, action, params);
      if (link) head.append(link);
      const count = el("div",null,"ao-count");
      count.append(el("strong",fmt(value)),el("span",suffix));
      item.append(head,count,el("p",note || "来源暂不可用，稍后刷新。"));
      grid.append(item);
      return item;
    }
    const t = card("TikTok · 新版",w?.actual,"按发布日确认",w &&
      `按预约日共 ${fmt(w.planned)} 条，已确认 ${fmt(w.confirmed)}，待补链接 ${fmt(w.missingLinks)}。无候选 ${fmt(w.noCandidate)}，失败 ${fmt(w.failed)}，待核对 ${fmt(w.review)}。`,
      "ttPromotionAuto","打开新版",false);
    const toggle = el("div",null,"ao-switch");
    for (const [key, title] of [["today","今天"],["week",dates]]) {
      const button = el("button",title);
      button.type = "button";
      button.setAttribute("aria-pressed",String(period === key));
      button.onclick = () => {
        draw(panel,data,key);
        panel.querySelector('button[aria-pressed="true"]')?.focus({preventScroll:true});
      };
      toggle.append(button);
    }
    t.append(toggle);
    const top = obj => Object.entries(obj || {}).sort((a,b) => b[1]-a[1])[0];
    const quota = top(f?.quotaByTemplate), review = top(f?.reviewByTemplate);
    const reviewFilter = {view:"tasks", result:"review", from:data.weekStart, to:data.weekEnd};
    const breakdown = f?.unknown == null ? "" : fmt(f.unknown) + " 条结果未知，" + fmt(f.checking) + " 条另标待确认。";
    const fc = card("Facebook · 自动发布", f?.review, "条结果待核对",f &&
      `${dates} 按计划日统计。${breakdown}${fmt(f.exhausted)} 条受素材上限影响，${fmt(f.onlyMissing)} 个 Page 每次都缺授权。`,
      "fbAutoPublishRuns","查看待核对任务",f?.review,reviewFilter);
    if (f) {
      const row = el("div",null,"ao-links");
      if (review) {
        const a = linkFor("fbAutoPublishRuns","模板 " + review[0] + " · " + review[1] + " 条待核对",{...reviewFilter, template_id:review[0]});
        if (a) row.append(a);
      }
      if (quota && /^\d+$/.test(quota[0]) && linkFor("fbAutoPublishTemplates","")) {
        const a = el("a","试算模板 " + quota[0],"ao-link");
        a.href = "/fb-auto-publish-template.html?id=" + quota[0] + "#capacityEstimate";
        row.append(a);
      }
      const pages = el("button","缺授权清单","ao-link");
      pages.type = "button";
      pages.onclick = async () => {
        pages.disabled = true;
        try {
          const result = await get("pages");
          if (result.checked !== data.checked || stale(result)) throw new Error();
          const rows = result.pages.filter(([id,n]) => /^\d+$/.test(id) && Number.isInteger(n));
          const csv = "\ufeffPage ID,缺授权次数\r\n" + rows.map(([id,n]) => `"=""${id}""",${n}`).join("\r\n");
          const a = el("a");
          a.href = URL.createObjectURL(new Blob([csv],{type:"text/csv;charset=utf-8"}));
          a.download = "fb-page-" + data.weekEnd + ".csv";
          a.click();
          setTimeout(() => URL.revokeObjectURL(a.href),1000);
        } catch (_) { pages.textContent = "清单已变化或不可用，请刷新"; }
        finally { pages.disabled = false; }
      };
      if (f.onlyMissing) row.append(pages);
      fc.append(row);
    }
    card("X · 标签自动发布", x?.review, "条需核对", x &&
      `今日按预约日统计。${fmt(x.scheduled)} 条已就绪，${fmt(x.timing)} 条时间冲突。结果不明时先核对回执。`,
      "xPostLogs","查今日待确认日志", x?.review || x?.timing,
      {task_source:"auto_publish",unknown_outcome:"1",run_date:data.checked.slice(0,10)});
    const other = (s?.custom_pending || 0) + (s?.unknown || 0) + (s?.accepted || 0);
    const held = s?.ownerHeld;
    const pendingText = held == null ? `另有 ${fmt(other)} 张待核实` :
      `${fmt(held)} 张待核对归属，${fmt(other - held)} 张待查入库结果`;
    const covers = card("YouTube · 封面入库",s && (s.pending || 0) + (s.ready || 0),"张等待入库",s &&
      `累计确认 ${fmt(s.confirmed || 0)} 张。${pendingText}。${dates} 创建的视频中，${fmt(m ? (m.youtube.unknown||0) : null)} 条结果未知。`,
      "youtubeAutoPublish","查看发布",other || m?.youtube?.unknown || s?.stalled >= 3);
    if (s?.stalled >= 3) covers.append(el("strong","合格封面连续 " + fmt(s.stalled) + " 轮未新增确认，请核对入库回执。"));
    if (s?.holds?.length) {
      const details = el("details");
      details.dataset.holds = ""; details.open = !!showHolds;
      details.append(el("summary","查看 " + fmt(s.holds.length) + " 张待核对封面" + (other > s.holds.length ? "（部分）" : "")));
      const list = el("div",null,"ao-holds");
      list.dataset.holdList = ""; list.tabIndex = 0;
      for (const item of s.holds) {
        const line = el("p");
        line.append(el("strong",item.owner ? "归属待查" : "回执待查"),
          document.createTextNode(" · 任务 " + (item.task || "—") + (item.video ? " · 视频 " + item.video : "")));
        list.append(line);
      }
      details.append(list);
      covers.append(details);
    }
    card("封面合成",m?.queued,"条排队中",m &&
      (m.done ? `今天创建并完成 ${fmt(m.done)} 条，平均等待 ${mins(m.wait)}，处理 ${mins(m.processing)}。` : "今日暂无完整耗时样本。"),
      "screenshots","查看任务",m?.wait > m?.processing);
    card("AI 图片日报",data.daily?.lag,"天延迟",data.daily &&
      `数据日 ${data.daily.date}，应到 ${data.daily.expected}。${data.daily.publishedBj ? "北京时间 " + data.daily.publishedBj + " 发布。" : "北京时间 09:00 后按昨日核对。"}`,
      "aiImageDaily","查看日报",data.daily?.lag);
    panel.append(grid);
    if (showHolds && previousScroll) {
      const list = panel.querySelector("[data-hold-list]");
      if (list) list.scrollTop = previousScroll;
    }
  }
  function mount(auth) {
    const root = $("aiWorkbench");
    if (!root || !auth?.authenticated || root.dataset.started) return;
    root.dataset.started = "yes";
    root.hidden = false;
    shortcuts(root);
    const jump = el("div",null,"ao-jump");
    for (const [id,title] of [["pmTotals","调度概况"],["pmWorkers","服务器"],["pmTaskRows","任务明细"]]) {
      const a = el("a",title,"ao-link");
      a.href = "#" + id;
      a.onclick = event => { event.preventDefault(); ($(id)?.closest("section") || $(id))?.scrollIntoView({block:"start"}); };
      jump.append(a);
    }
    const focus = el("button","查看今日全部待核对任务","ao-link");
    focus.type = "button";
    focus.onclick = () => {
      $("pmWindow").value = "today";
      for (const id of ["pmChannel","pmStage","pmHost"]) $(id).value = "";
      $("pmStatus").value = "unknown";
      $("pmChannel").dispatchEvent(new Event("change"));
      $("pmTaskRows").closest("section").scrollIntoView();
    };
    jump.append(focus);
    if (auth.user?.is_admin) {
      const section = el("details",null,"ao-panel");
      section.open = true;
      const header = el("summary","待办与进度");
      const status = el("span","正在读取各平台回执…");
      header.append(status);
      const body = el("div");
      section.append(header,body);
      root.append(section);
      let busy = false, blocked = false;
      const refresh = async () => {
        if (busy || blocked || document.hidden || !section.open) return;
        busy = true;
        try {
          const data = await get("summary");
          if (blocked) return;
          if (stale(data)) throw new Error();
          const period = body.querySelector(".ao-switch button:last-child[aria-pressed=true]") ? "week" : "today";
          status.textContent = "北京时间 " + stamp(data) + " · 每 5 分钟更新 · 独立于下方筛选";
          draw(body,data,period);
        } catch (err) {
          body.replaceChildren();
          if (blocked) return;
          if (err.status === 401) window.dispatchEvent(new Event("pm-session-expired"));
          blocked = [401,403].includes(err.status);
          status.textContent = blocked ? "登录或权限已变化，请重新进入" : "快照延迟或不可用，原调度监测仍可查看";
          if (blocked) section.hidden = true;
        } finally { busy = false; }
      };
      $("pmRefresh").addEventListener("click", refresh);
      document.addEventListener("visibilitychange",refresh);
      section.addEventListener("toggle",refresh);
      const timer = setInterval(refresh, 300000);
      window.addEventListener("pm-access-ended", () => {
        blocked = true; clearInterval(timer); root.replaceChildren(); root.hidden = true;
      }, {once:true});
      refresh();
    }
    root.append(jump);
  }
  async function preview(templateId, version) {
    const anchor = $("capacityEstimate");
    if (!anchor || !templateId) return;
    const panel = el("section",null,"ao-preview");
    anchor.after(panel);
    try {
      const data = await get("summary");
      if (stale(data) || !data.fb) throw new Error();
      const runs = data.fb.samples[templateId+"."+version];
      if (!runs?.length) {
        panel.textContent = "近 7 个完整日以来没有该版本可比的已结束批次。可用批次会在结束后展示。";
        return;
      }
      const head = el("div",null,"ao-head"), picker = el("select");
      picker.setAttribute("aria-label","历史对照批次");
      runs.forEach((r,i) => picker.add(new Option("批次 #" + r.run,i)));
      head.append(el("strong","同版本批次试算 · v" + version),picker);
      const counts = el("div",null,"ao-grid"), note = el("p");
      const controls = el("div",null,"ao-trial");
      const input = el("input");
      input.id = "aoTrialLimit";
      // The sandbox value must never validate or submit the real template form.
      input.setAttribute("form","aoWhatIf");
      input.onkeydown = event => { if (event.key === "Enter") event.preventDefault(); };
      input.type = "number"; input.min = "0"; input.step = "1";
      input.max = "9007199254740991"; input.placeholder = "默认";
      const label = el("label","试算每素材可分配的 Page 数");
      label.htmlFor = input.id;
      const reset = el("button","使用表单值","ao-link"); reset.type = "button";
      controls.append(label,input,reset,el("span","仅供试算，不写入模板"));
      panel.append(head,counts,controls,note);
      for (const node of [picker,input]) node.addEventListener("input", event => event.stopPropagation());
      function update() {
        const r = runs[Number(picker.value)];
        const cap = input.value === "" ? null : Number(input.value);
        const target = Math.max(0,r.queued+r.exhausted);
        counts.replaceChildren();
        for (const [label,val] of [["计划",fmt(r.planned)],["分配入队",fmt(r.queued)+" · "+rate(r.queued,r.planned)],
            ["发布确认",fmt(r.confirmed)+" · "+rate(r.confirmed,r.queued)],["上限跳过",fmt(r.exhausted)]]) {
          const box = el("div");
          box.append(el("span",label),el("strong",val));
          counts.append(box);
        }
        let estimate = !input.validity.valid ? "请填写不小于 0 的整数。" : "沿用默认上限，暂不推算变化。";
        if (Number.isSafeInteger(cap) && cap > 0 && r.materials > 0 && cap <= Number.MAX_SAFE_INTEGER / r.materials) {
          const ceiling = Math.min(target, r.materials*cap);
          estimate = `按已用素材与配额估算，最多覆盖 ${fmt(ceiling)} 条。覆盖入队和上限跳过共 ${fmt(target)} 条，至少还需 ${fmt(Math.max(0, Math.ceil(target / cap)-r.materials))} 种素材。`;
        } else if (cap === 0 && !input.validity.badInput) estimate = "当前填写不限次数，仍须满足语种、授权和冷却条件。";
        note.textContent = `本批使用 ${fmt(r.materials)} 种原始素材，缺授权 ${fmt(r.denied)} 条。${estimate} 分配率按计划计算，确认率按入队计算。未计入语种与冷却限制。`;
      }
      picker.onchange = update;
      function copyLimit() {
        input.value = $("materialPageLimit").value;
        update();
      }
      $("materialPageLimit").addEventListener("input",copyLimit);
      reset.onclick = copyLimit;
      input.oninput = update;
      copyLimit();
      if (location.hash === "#capacityEstimate") anchor.scrollIntoView({block:"center"});
    } catch (err) {
      panel.textContent = "暂时无法读取历史批次，仍可编辑模板。";
    }
  }
  window.AiWorkbench = {mount,preview,get,stale};
})();
