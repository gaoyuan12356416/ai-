(() => {
  "use strict";

  const ui = window.FBAutoPublishUI;
  const state = {
    templates: [],
    total: 0,
    limit: 50,
    offset: 0,
    filterStatus: "",
    busyIds: new Set(),
    material: null,
    materialBusy: false,
    draftNamespace: "",
  };

  function isEnabled(item) {
    return String(item && item.status || "").toLowerCase() === "enabled";
  }

  function scheduleSummary(config) {
    const schedule = config && config.schedule || {};
    if (!["fixed", "random"].includes(schedule.mode)) return {frequency: "未设置", details: ""};
    const maximum = schedule.mode === "fixed" ? (schedule.times || []).length : Number(schedule.daily_count || 0);
    const custom = Array.isArray(config.page_daily_limits) || config.default_daily_count !== undefined;
    const rows = custom ? (config.page_daily_limits || []) : [];
    const counts = rows.map(row => Math.min(maximum, Number(row.daily_count || 0)));
    const fallback = Math.min(maximum, Number(config.default_daily_count ?? maximum));
    const activeCounts = [...new Set([...counts, fallback].filter(count => count > 0))].sort((a, b) => a - b);
    const frequency = activeCounts.length === 0
      ? "所有 Page 每天上限 0 次（暂停）"
      : activeCounts.length === 1
        ? "每个启用 Page 每天上限 " + activeCounts[0] + " 次"
        : "启用 Page 每天上限 " + activeCounts[0] + "–" + activeCounts[activeCounts.length - 1] + " 次（按 Page 配置）";
    const timing = schedule.mode === "fixed"
      ? "固定 " + maximum + " 个候选时段：" + (schedule.times || []).join(", ") + (config.stagger_minutes ? "（各时段后错峰 " + config.stagger_minutes + " 分钟）" : "")
      : "每日随机 " + maximum + " 个候选时刻：" + String(schedule.start || "—") + "–" + String(schedule.end || "—");
    const details = [timing + "（北京时间）"];
    if (custom) {
      details.push("已配置 " + counts.filter(count => count > 0).length + " 个 Page 安排发布、" + counts.filter(count => count === 0).length + " 个暂停");
      details.push("已配置 Page 合计上限 " + counts.reduce((sum, count) => sum + count, 0) + " 条/日");
      details.push(fallback ? "未列 Page 每天上限 " + fallback + " 次" : "未列 Page 暂停");
    }
    if (config.drama_cooldown_hours) details.push("同剧冷却 " + Number(config.drama_cooldown_hours) + "h");
    details.push("实际数量受授权、候选与冷却限制");
    return {frequency, details: details.join(" · ")};
  }

  async function loadGroups() {
    const data = await ui.api(ui.API_BASE + "/groups");
    const summary = data.summary || {};
    ui.byId("groupCount").textContent = summary.total_groups ?? 0;
    ui.byId("pageCount").textContent = summary.total_pages ?? 0;
    ui.byId("publishableCount").textContent = summary.publishable_pages ?? 0;
    ui.byId("missingCount").textContent = summary.missing_token_pages ?? 0;
  }

  function updatePager() {
    const page = Math.floor(state.offset / state.limit) + 1;
    const pages = Math.max(1, Math.ceil(state.total / state.limit));
    ui.byId("pageInfo").textContent = "第 " + page + " / " + pages + " 页，共 " + state.total + " 个模板";
    ui.byId("prevPage").disabled = state.offset <= 0;
    ui.byId("nextPage").disabled = state.offset + state.limit >= state.total;
  }

  function renderTemplates() {
    const body = ui.byId("templateRows");
    if (!state.templates.length) {
      body.innerHTML = '<tr><td colspan="5" class="empty">暂无符合条件的模板，请点击“创建模板”开始配置。</td></tr>';
      updatePager();
      return;
    }
    body.innerHTML = state.templates.map(templateRow).join("");
    updatePager();
  }

  function manualKey(id) {
    return "fb-run:" + state.draftNamespace + ":" + state.manualActor + ":" + id;
  }

  function pendingPlan(id) {
    try {
      const raw = localStorage.getItem(manualKey(id));
      if (!raw) return null;
      const value = JSON.parse(raw);
      if (Number.isInteger(value.expected_version) && typeof value.operation_id === "string" &&
          /^[a-z0-9][a-z0-9._:-]{15,99}$/i.test(value.operation_id)) return value;
    } catch (_) {}
    return {invalid:true};
  }

  function planNotice(id, message, runId, planId) {
    const panel = ui.byId("planReceipt");
    const link = document.createElement("a");
    link.className = "button small link-button";
    link.href = "/fb-auto-publish-runs.html?template_id=" + id + "&trigger_type=manual" +
      (runId ? "&run_id=" + runId : planId ? "&plan_id=" + planId : "");
    link.textContent = runId ? "查看批次 #" + runId : "核对手动记录";
    panel.hidden = false;
    panel.replaceChildren(document.createTextNode(message + "  "),link);
  }

  async function submitManual(item, id, previous) {
    const key = manualKey(id);
    const version = ui.templateVersion(item);
    const current = pendingPlan(id);
    if (current?.invalid || !state.manualActor) {
      planNotice(id, "无法安全保存操作编号，请检查登录和浏览器存储。没有发送请求。");
      return;
    }
    if (current?.operation_id !== previous?.operation_id) {
      planNotice(id,"另一窗口已更新本次操作，请核对记录。");
      return;
    }
    if (current && current.expected_version !== version) {
      planNotice(id, "上次请求为 v" + current.expected_version + "，当前版本已变化。请先查看手动记录。");
      return;
    }
    const request = current || {expected_version:version,operation_id:ui.operationId()};
    try {
      localStorage.setItem(key,JSON.stringify(request));
    } catch (_) {
      planNotice(id,"无法保存本次编号，未向服务器提交。");
      return;
    }
    try {
      const result = await ui.api(ui.API_BASE + "/templates/" + id + "/run-now", {
        method:"POST",body:JSON.stringify(request),signal:AbortSignal.timeout(45000)
      });
      const plan = ui.positiveId(result.due_slot_id);
      if (!plan || result.operation_id !== request.operation_id) throw new Error("unconfirmed");
      if (pendingPlan(id)?.operation_id === request.operation_id) localStorage.removeItem(key);
      planNotice(id,"模板 #" + id + " 的手动计划 #" + plan + (result.idempotent ? " 已核实。" : " 已接收。"), ui.positiveId(result.run_id), plan);
    } catch (_) {
      planNotice(id,"模板 #" + id + " 提交结果待确认。刷新后仍可核对同一计划，请勿重建。");
    }
  }

  function templateRow(item) {
    const config = item.config || {};
    const schedule = scheduleSummary(config);
    const id = ui.positiveId(item.id || item.template_id);
    const version = ui.templateVersion(item);
    const enabled = isEnabled(item);
    const poolIds = Array.isArray(config.group_ids) ? config.group_ids.map(ui.escapeHtml).join(", ") : "";
    const busy = state.busyIds.has(id) ? " disabled" : "";
    const productText = config.material_products?.includes("社媒moboreel")
      ? config.material_products.map(p => p === "社媒moboreel" ? "社媒 MoboReels" : p).join("、")
      : config.product || "—";
    const runDisabled = state.busyIds.has(id) || !enabled ? " disabled" : "";
    const pending = pendingPlan(id);
    const runTitle = enabled ? "" : ' title="请先启用模板"';
    return [
      '<tr data-template-id="', id, '">',
      "<td><strong>", ui.escapeHtml(item.name || config.name || ("模板 " + id)), "</strong><br><small>v", version, " · ",
      ui.escapeHtml(({random_overlay: "随机排重模板", original: "不制作（使用原视频）"})[config.video_template] || "视频模板缺失"), "</small></td>",
      "<td>", ui.escapeHtml(productText), " / ", poolIds || "未选择 Page 池", "</td>",
      '<td><div class="template-status-control"><span class="badge ', enabled ? "success" : "warning", '">', enabled ? "已启用" : "已停用", '</span>',
      '<button class="template-status-switch" type="button" role="switch" aria-checked="', String(enabled),
      '" aria-busy="', String(state.busyIds.has(id)), '" aria-label="', ui.escapeHtml(item.name || config.name || ("模板 " + id)),
      ' 自动发布" title="', enabled ? "点击暂停自动发布" : "点击启用自动发布", '" data-action="toggle" data-template-id="', id, '"', busy, '></button></div></td>',
      "<td><strong>", ui.escapeHtml(schedule.frequency), "</strong><br><small>", ui.escapeHtml(schedule.details), "</small></td>",
      '<td><div class="table-actions">',
      '<a class="button small link-button" href="/fb-auto-publish-template.html?v=20260820-list-only-v2&id=', id, '">编辑</a>',
      '<button class="button small" type="button" data-action="copy" data-template-id="', id, '"', busy, '>复制</button>',
      '<a class="button small link-button" href="/fb-auto-publish-runs.html?template_id=', id, '">记录</a>',
      '<button class="button small" type="button" data-action="run" data-template-id="', id, '"', runDisabled, runTitle, ">", pending ? "核对本次执行" : "手动执行", "</button>",
      pending ? '<button type="button" class="button small" data-action="archive" data-template-id="'+id+'"'+busy+'>已人工核对</button>' : "",
      '<details class="ao-more"><summary>更多操作</summary><div>',
      '<button class="button small primary" type="button" data-action="material" data-template-id="', id, '"', busy, ">爆款素材发布</button>",
      '<button class="button small primary" type="button" data-action="drama" data-template-id="', id, '"', busy, ">爆款剧发布</button>",
      '<button class="button small danger" type="button" data-action="delete" data-template-id="', id, '"', busy, '>删除</button>',
      '</div></details>',
      "</div></td>",
      "</tr>",
    ].join("");
  }

  function updateRowState(id) {
    const item = findTemplate(id);
    const row = ui.byId("templateRows").querySelector(`tr[data-template-id="${id}"]`);
    if (!item || !row) return;
    const busy = state.busyIds.has(id);
    const enabled = isEnabled(item);
    row.querySelectorAll("button").forEach(button => {
      button.disabled = busy || (button.dataset.action === "run" && !enabled);
    });
    const badge = row.querySelector(".template-status-control .badge");
    badge.className = "badge " + (enabled ? "success" : "warning");
    badge.textContent = enabled ? "已启用" : "已停用";
    const toggle = row.querySelector('[role="switch"]');
    toggle.setAttribute("aria-checked", String(enabled));
    toggle.setAttribute("aria-busy", String(busy));
    toggle.title = enabled ? "点击暂停自动发布" : "点击启用自动发布";
    const run = row.querySelector('[data-action="run"]');
    if (enabled) run.removeAttribute("title");
    else run.title = "请先启用模板";
  }

  function applyTemplateUpdate(id, payload) {
    const next = ui.readItem(payload);
    if (ui.positiveId(next.id || next.template_id) !== id || !["enabled", "disabled"].includes(next.status) || !ui.templateVersion(next)) {
      throw new Error("模板状态返回不完整，请核对后重试。");
    }
    const index = state.templates.findIndex(item => ui.positiveId(item.id || item.template_id) === id);
    if (index < 0) return next;
    const previous = state.templates[index];
    const current = { ...previous, ...next };
    state.templates[index] = current;
    // A version conflict can include new configuration. Replace only that row.
    if (ui.templateVersion(previous) !== ui.templateVersion(current)) {
      const row = ui.byId("templateRows").querySelector(`tr[data-template-id="${id}"]`);
      if (row) {
        const hadFocus = row.contains(document.activeElement);
        const holder = document.createElement("tbody");
        holder.innerHTML = templateRow(current);
        const replacement = holder.firstElementChild;
        row.replaceWith(replacement);
        if (hadFocus) replacement.querySelector('[role="switch"]').focus({ preventScroll: true });
      }
    }
    updateRowState(id);
    return current;
  }

  async function toggleTemplate(item) {
    const id = ui.positiveId(item.id || item.template_id);
    const action = isEnabled(item) ? "disable" : "enable";
    const restoreFocus = document.activeElement?.matches(`[role="switch"][data-template-id="${id}"]`);
    state.busyIds.add(id);
    updateRowState(id);
    let updated;
    try {
      const payload = await ui.api(ui.API_BASE + "/templates/" + id + "/" + action, {
        method: "POST", body: JSON.stringify({ expected_version: ui.templateVersion(item) }),
      });
      updated = applyTemplateUpdate(id, payload);
      ui.showToast(isEnabled(updated) ? "模板已启用。" : "模板已停用。");
    } catch (error) {
      try {
        updated = applyTemplateUpdate(id, await ui.api(ui.API_BASE + "/templates/" + id));
      } catch (_) {
        // Keep the last confirmed state and never retry an uncertain write.
      }
      ui.showToast(error.message || "状态更新失败，请核对后重试。", true);
    } finally {
      state.busyIds.delete(id);
      updateRowState(id);
      if (restoreFocus && document.activeElement === document.body) {
        ui.byId("templateRows").querySelector(`[role="switch"][data-template-id="${id}"]`)?.focus({ preventScroll: true });
      }
    }
    if (updated && state.filterStatus && updated.status !== state.filterStatus) {
      state.offset = Math.min(state.offset, Math.floor(Math.max(0, state.total - 2) / state.limit) * state.limit);
      await loadTemplates({ quiet: true });
    }
  }

  async function loadTemplates({ quiet = false } = {}) {
    const params = new URLSearchParams({
      limit: String(state.limit),
      offset: String(state.offset),
    });
    const query = ui.byId("filterQuery").value.trim();
    const status = ui.byId("filterStatus").value;
    if (query) params.set("q", query);
    if (status) params.set("status", status);
    if (!quiet) ui.byId("templateRows").innerHTML = '<tr><td colspan="5" class="empty">正在加载模板…</td></tr>';
    try {
      const data = await ui.api(ui.API_BASE + "/templates?" + params.toString());
      state.templates = Array.isArray(data.items) ? data.items : [];
      state.total = Math.max(0, Number(data.total || 0));
      state.filterStatus = status;
      renderTemplates();
      return true;
    } catch (error) {
      if (quiet) {
        ui.showToast(error.message || "模板列表刷新失败", true);
        return false;
      }
      state.templates = [];
      state.total = 0;
      ui.byId("templateRows").innerHTML = '<tr><td colspan="5" class="empty">模板列表加载失败：' + ui.escapeHtml(error.message || "请求失败") + "</td></tr>";
      updatePager();
      ui.showToast(error.message || "模板列表加载失败", true);
      return false;
    }
  }

  function findTemplate(id) {
    return state.templates.find(item => ui.positiveId(item.id || item.template_id) === id) || null;
  }

  const skipReasons = {
    fb_auto_page_frequency_limit: "Page 已暂停",
    fb_page_missing_eligible_token: "缺少有效发布授权",
    fb_auto_page_unknown_block: "历史发布结果待核验",
    fb_auto_material_active: "该素材已有待执行或执行中的任务",
    fb_auto_material_cooldown: "近 14 天已使用该素材",
    fb_auto_page_task_conflict: "该 Page 同一时点已有发布任务",
    page_paused: "Page 已暂停", paused_page: "Page 已暂停", page_daily_limit_zero: "Page 已暂停",
    missing_eligible_token: "缺少有效发布授权", page_unknown: "历史发布结果待核验",
    same_material_cooldown: "近 14 天已使用或正在使用该素材",
    same_material_reserved: "该素材已有待发布任务", material_reserved: "该素材已有待发布任务",
  };
  // A proxy can return 400 after the sidecar committed (for example if audit
  // logging fails). Only explicit pre-reservation business codes release a draft.
  const materialRejections = new Set([
    "fb_auto_version_conflict", "fb_auto_template_disabled", "fb_auto_video_template_required",
    "fb_auto_live_gate_closed", "fb_auto_prebuild_gate_closed", "fb_auto_page_pool_empty",
    "fb_auto_page_scope_invalid", "fb_auto_legacy_queue_conflict", "fb_auto_page_template_conflict",
    "fb_auto_capacity_snapshot_changed", "fb_auto_capacity_exceeded", "fb_auto_material_identity_invalid",
    "fb_auto_material_not_found", "fb_auto_source_data_invalid", "fb_auto_material_invalid",
    "fb_auto_material_url_invalid", "fb_auto_material_drama_unavailable", "fb_auto_material_blacklisted",
    "fb_auto_material_description_invalid", "fb_auto_material_duration_invalid", "fb_auto_material_probe_failed",
  ]);

  function materialStorageKey(id) {
    return "fb-hit-material:" + state.draftNamespace + ":" + id;
  }

  function materialStatus(message, isError = false) {
    ui.byId("materialStatus").textContent = message;
    ui.byId("materialStatus").className = "status-line" + (isError ? " error" : "");
  }

  function renderMaterialResult(result) {
    const queued = Number(result.queued || 0);
    const skipped = Number(result.skipped || 0);
    materialStatus("运行 #" + result.run_id + " 已创建：" + queued + " 条素材已分别匹配 Page，" + skipped + " 条素材未匹配。" + (queued ? "发布进度请查看记录。" : "本轮没有可发布的 Page。"));
    ui.byId("materialResult").classList.remove("hidden");
    ui.byId("materialAssignments").replaceChildren();
    for (const entry of result.assignments || []) {
      const row = document.createElement("p");
      const time = new Date(entry.timing.publish_at_utc).toLocaleString("zh-CN", {timeZone:"Asia/Shanghai",hour12:false});
      row.textContent = `素材 ${entry.material_id} → Page ${entry.page_id} · 北京时间 ${time}`;
      ui.byId("materialAssignments").appendChild(row);
    }
    ui.byId("materialRunLink").href = "/fb-auto-publish-runs.html?run_id=" + ui.positiveId(result.run_id);
    const rows = Array.isArray(result.skipped_materials) ? result.skipped_materials : (result.skipped_pages || []);
    ui.byId("materialSkipped").classList.toggle("hidden", !rows.length);
    ui.byId("materialSkippedSummary").textContent = "查看 " + rows.length + " 条未匹配记录的原因";
    ui.byId("materialSkippedRows").innerHTML = rows.map(row => "<tr><td>" + ui.escapeHtml(row.material_id || row.page_id) + "</td><td>" + ui.escapeHtml(row.message || skipReasons[row.reason] || row.reason || "暂不可发布") + "</td></tr>").join("");
    ui.byId("materialSubmit").classList.add("hidden");
    ui.byId("materialNew").classList.remove("hidden");
    ui.byId("materialClose").textContent = "关闭";
    ui.byId("hitMaterialId").readOnly = true;
  }

  function openMaterialDialog(item, fresh = false) {
    const id = ui.positiveId(item.id || item.template_id);
    let saved = null;
    try {
      saved = fresh ? null : JSON.parse(window.sessionStorage.getItem(materialStorageKey(id)) || "null");
      if (fresh) window.sessionStorage.removeItem(materialStorageKey(id));
    } catch (_error) { /* Submission will require durable browser storage. */ }
    state.material = {id, item, draft: saved && saved.draft || null, result: saved && saved.result || null};
    ui.byId("materialTemplateName").textContent = item.name || item.config?.name || "模板 " + id;
    ui.byId("hitMaterialId").value = state.material.draft?.material_ids?.join("\n") || state.material.draft?.material_id || "";
    ui.byId("hitMaterialId").readOnly = Boolean(state.material.draft);
    ui.byId("materialResult").classList.add("hidden");
    ui.byId("materialNew").classList.add("hidden");
    ui.byId("materialSubmit").classList.remove("hidden");
    ui.byId("materialSubmit").disabled = false;
    ui.byId("materialSubmit").textContent = state.material.draft ? "重试确认" : "确认发布";
    ui.byId("materialClose").textContent = "取消";
    materialStatus(state.material.draft ? "上次提交尚未确认结果，请重试确认同一轮任务。" : "确认后将按模板设置排队发布。", Boolean(state.material.draft));
    if (state.material.result) renderMaterialResult(state.material.result);
    if (!ui.byId("materialDialog").open) ui.byId("materialDialog").showModal();
    ui.byId("hitMaterialId").focus();
  }

  async function submitMaterial(event) {
    event.preventDefault();
    const current = state.material;
    if (!current || state.materialBusy || current.result) return;
    const materialIds = [...new Set(ui.byId("hitMaterialId").value.trim().split(/[\s,，;；]+/))];
    if (!materialIds.length || materialIds.length > 200 || materialIds.some(id => !/^[1-9][0-9]{0,30}$/.test(id))) {
      materialStatus("请输入 1–200 条有效数字素材 ID，用换行、逗号或空格分隔。", true);
      return;
    }
    if (!current.draft) current.draft = {expected_version: ui.templateVersion(current.item), material_ids: materialIds, operation_id: ui.operationId()};
    try {
      window.sessionStorage.setItem(materialStorageKey(current.id), JSON.stringify({draft: current.draft}));
    } catch (_error) {
      current.draft = null;
      materialStatus("浏览器无法保存本次提交，请允许本站存储后重试。尚未发送发布请求。", true);
      return;
    }
    state.materialBusy = true;
    state.busyIds.add(current.id);
    ui.byId("materialSubmit").disabled = true;
    ui.byId("materialClose").disabled = true;
    ui.byId("hitMaterialId").readOnly = true;
    materialStatus("正在核对素材和 Page，并创建本轮任务…");
    renderTemplates();
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 125000);
    try {
      const response = await fetch(ui.API_BASE + "/templates/" + current.id + "/run-now", {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: {"Content-Type": "application/json"}, body: JSON.stringify(current.draft), signal: controller.signal,
      });
      const result = await response.json();
      if (!response.ok) {
        const error = new Error(result.message || "发布请求未完成");
        error.rejected = materialRejections.has(result.code || result.error);
        throw error;
      }
      if (result.ok !== true || !ui.positiveId(result.run_id)) throw new Error("未取得有效的运行记录");
      current.result = result;
      try { window.sessionStorage.setItem(materialStorageKey(current.id), JSON.stringify({draft: current.draft, result})); } catch (_error) { /* The original request remains replayable. */ }
      renderMaterialResult(result);
    } catch (error) {
      if (error.rejected) {
        current.draft = null;
        try { window.sessionStorage.removeItem(materialStorageKey(current.id)); } catch (_error) { /* Keep the visible error. */ }
        ui.byId("hitMaterialId").readOnly = false;
        ui.byId("materialSubmit").textContent = "确认发布";
        materialStatus(error.message, true);
      } else {
        ui.byId("materialSubmit").textContent = "重试确认";
        materialStatus("尚未确认提交结果。点击“重试确认”查询或继续同一轮任务，不会重复创建。", true);
      }
    } finally {
      window.clearTimeout(timeout);
      state.materialBusy = false;
      state.busyIds.delete(current.id);
      ui.byId("materialSubmit").disabled = false;
      ui.byId("materialClose").disabled = false;
      renderTemplates();
    }
  }

  async function handleAction(event) {
    const button = event.target.closest("button[data-action][data-template-id]");
    if (!button || !ui.byId("templateRows").contains(button)) return;
    const id = ui.positiveId(button.dataset.templateId);
    const item = findTemplate(id);
    if (!item || state.busyIds.has(id)) return;
    const action = button.dataset.action;
    if (action === "toggle") { await toggleTemplate(item); return; }
    const enabled = isEnabled(item);
    if (action === "run" && !enabled) {
      ui.showToast("模板已停用，请先启用后再手动执行。", true);
      return;
    }
    if (action === "drama") { await window.HitDramaPublish.open("fb", id); return; }
    if (action === "material") {
      await window.CandidatePoolPublish.open("fb", id, "material");
      return;
    }
    const previous = pendingPlan(id);
    if (action === "archive") {
      const checked = await ui.confirmAction("确认已核对手动记录", "仅在已确认上次计划结果时清除本地待核对标记。不会取消服务器计划。");
      if (checked && previous && pendingPlan(id)?.operation_id === previous.operation_id) {
        try { localStorage.removeItem(manualKey(id)); } catch (_) { ui.showToast("无法清除本地标记",true); }
        ui.byId("planReceipt").hidden = true;
        renderTemplates();
      }
      return;
    }
    const accepted = action === "copy"
      ? await ui.confirmAction("复制模板", "将复制全部模板配置，新模板默认停用，复制后可继续编辑。")
      : action === "delete"
      ? await ui.confirmAction("删除模板", "确认删除“" + (item.name || id) + "”？删除后将从模板列表移除并停止新调度；已生成任务和历史发布记录保留。")
      : previous ? await ui.confirmAction("核对本次执行", "使用上次操作编号查询或继续同一计划。如果前一次未送达，确认后会提交这次计划。")
      : await ui.confirmAction("确认手动执行", "将创建可追踪的手动计划，由后台异步冻结 Page 和素材。确认继续？");
    if (!accepted) return;
    state.busyIds.add(id);
    renderTemplates();
    let listFailed = false;
    try {
      const version = ui.templateVersion(item);
      if (action === "copy" || action === "delete") {
        const result = await ui.api(ui.API_BASE + "/templates/" + id + "/" + action, {
          method: "POST", body: JSON.stringify({ expected_version: version }),
        });
        if (action === "copy") {
          const copiedId = ui.positiveId(result.template && result.template.id);
          if (!copiedId) throw new Error("复制响应缺少模板 ID，请刷新列表核对。");
          ui.showToast("模板已复制，新模板默认停用。");
          window.location.href = "/fb-auto-publish-template.html?id=" + copiedId;
          return;
        }
        ui.showToast("模板已删除，已生成任务和历史记录保留。");
      } else if (action === "run") {
        const execute = () => submitManual(item,id,previous);
        if (navigator.locks) await navigator.locks.request(manualKey(id),execute);
        else await execute();
      }
      listFailed = !(await loadTemplates());
    } catch (error) {
      ui.showToast(error.message || "操作失败", true);
    } finally {
      state.busyIds.delete(id);
      if (!listFailed) renderTemplates();
    }
  }

  function bindEvents() {
    ui.byId("materialForm").addEventListener("submit", event => void submitMaterial(event));
    ui.byId("materialClose").addEventListener("click", () => {
      if (!state.materialBusy) ui.byId("materialDialog").close();
    });
    ui.byId("materialDialog").addEventListener("cancel", event => {
      if (state.materialBusy) event.preventDefault();
    });
    ui.byId("materialNew").addEventListener("click", () => {
      if (state.material && !state.materialBusy) openMaterialDialog(findTemplate(state.material.id) || state.material.item, true);
    });
    ui.byId("templateFilters").addEventListener("submit", event => {
      event.preventDefault();
      state.offset = 0;
      void loadTemplates();
    });
    ui.byId("resetFilters").addEventListener("click", () => {
      ui.byId("templateFilters").reset();
      state.offset = 0;
      void loadTemplates();
    });
    ui.byId("reloadTemplates").addEventListener("click", () => void loadTemplates());
    ui.byId("templateRows").addEventListener("click", event => void handleAction(event));
    ui.byId("prevPage").addEventListener("click", () => {
      state.offset = Math.max(0, state.offset - state.limit);
      void loadTemplates();
    });
    ui.byId("nextPage").addEventListener("click", () => {
      if (state.offset + state.limit >= state.total) return;
      state.offset += state.limit;
      void loadTemplates();
    });
  }

  void ui.boot({
    onReady: async auth => {
      const user = auth && auth.user || {};
      state.manualActor = user.user_id || user.open_id || user.id || user.email;
      state.draftNamespace = String(user.tenant_key || "") + ":" + String(user.user_id || user.open_id || user.id || "current");
      window.addEventListener("storage",event=>{
        if (event.key?.startsWith("fb-run:") && !state.busyIds.size) renderTemplates();
      });
      bindEvents();
      await Promise.all([loadGroups(), loadTemplates()]);
    },
  });
})();
