(function () {
  "use strict";

  const ui = window.XAutoPublish;
  const state = {
    page: 1,
    pageSize: 20,
    total: 0,
    runs: [],
    templates: [],
    pollTimer: 0,
    detailRequest: 0,
    terminating: new Set(),
  };

  const STATUS_LABELS = {
    queued: "等待执行",
    scheduled: "等待执行",
    running: "未结束",
    pending: "等待执行",
    selecting: "筛选中",
    filtering: "筛选中",
    no_candidate: "没有合适素材",
    reserved: "素材已锁定",
    preparing: "视频准备中",
    retry_wait: "等待重试",
    ready: "等待发布",
    publishing: "发布中",
    reconciling: "结果核对中",
    completed: "已完成",
    completed_needs_review: "已结束 · 需核实",
    review_required: "执行已结束，结果需核实",
    partial_failed: "部分失败",
    published: "已发布",
    failed: "失败",
    needs_review: "结果待确认",
    unknown: "结果待确认",
    canceled: "已终止",
    skipped: "已跳过",
  };

  function runId(item) {
    return ui.positiveId(item && (item.id || item.run_id));
  }

  function statusLabel(value) {
    const normalized = String(value || "").toLowerCase();
    return STATUS_LABELS[normalized] || value || "未知";
  }

  function triggerLabel(value) {
    const normalized = String(value || "").toLowerCase();
    if (["manual", "run_now"].includes(normalized)) return "手动执行";
    if (["auto", "scheduled", "timer", "automatic"].includes(normalized)) return "自动定时";
    return value || "—";
  }

  function countValue(item, names, fallback) {
    for (const name of names) {
      if (!item || item[name] == null || item[name] === "") continue;
      const value = Number(item && item[name]);
      if (Number.isFinite(value)) return value;
    }
    return fallback;
  }

  const TASK_COUNT_LABELS = ui.taskCategories;

  function taskCounts(item, total) {
    const counts = { review_required: 0, ...ui.objectValue(item.task_counts) };
    const values = Object.keys(TASK_COUNT_LABELS).map(key => counts[key]);
    if (!values.every(value => Number.isInteger(value) && value >= 0)) return null;
    return values.reduce((sum, value) => sum + value, 0) === total ? counts : null;
  }

  function setEmpty(message) {
    const body = ui.byId("runRows");
    ui.clear(body);
    const row = ui.element("tr");
    row.appendChild(ui.element("td", { className: "empty", text: message, attributes: { colspan: "8" } }));
    body.appendChild(row);
  }

  function renderTemplateOptions() {
    const select = ui.byId("filterTemplateId");
    const selected = select.value || new URLSearchParams(location.search).get("template_id") || "";
    ui.clear(select);
    select.appendChild(ui.element("option", { text: "全部模板", attributes: { value: "" } }));
    state.templates.forEach(item => {
      const id = ui.positiveId(item.id || item.template_id);
      if (!id) return;
      const option = ui.element("option", { text: item.name || `模板 ${id}`, attributes: { value: id } });
      if (id === selected) option.selected = true;
      select.appendChild(option);
    });
  }

  function renderStats(payload) {
    const summary = ui.objectValue(payload && (payload.summary || payload.counts));
    const activeStatuses = new Set(["queued", "scheduled", "running", "filtering", "preparing", "publishing", "reconciling"]);
    const completeStatuses = new Set(["completed", "published"]);
    const attentionStatuses = new Set(["partial_failed", "failed", "needs_review", "completed_needs_review"]);
    ui.setText(ui.byId("totalCount"), state.total, "0");
    ui.setText(ui.byId("activeCount"), ui.numberValue(summary.active, state.runs.filter(item => activeStatuses.has(String(item.status || "").toLowerCase())).length), "0");
    ui.setText(ui.byId("completedCount"), ui.numberValue(summary.completed, state.runs.filter(item => completeStatuses.has(String(item.status || "").toLowerCase())).length), "0");
    ui.setText(ui.byId("attentionCount"), ui.numberValue(summary.attention, state.runs.filter(item => attentionStatuses.has(String(item.status || "").toLowerCase())).length), "0");
  }

  function renderRuns() {
    const body = ui.byId("runRows");
    ui.clear(body);
    if (!state.runs.length) {
      setEmpty("没有符合条件的运行记录。");
      return;
    }
    state.runs.forEach(item => {
      const id = runId(item);
      const status = String(item.display_status || item.status || "").toLowerCase();
      const row = ui.element("tr");
      ui.appendTextCell(row, ui.formatTime(item.triggered_at || item.created_at || item.scheduled_at || item.scheduled_at_utc));

      const templateCell = ui.element("td");
      const primary = ui.element("div", { className: "primary-cell" });
      primary.appendChild(ui.element("strong", { text: item.template_name || `模板 ${item.template_id || "—"}` }));
      primary.appendChild(ui.element("span", { className: "secondary mono", text: `Run ${id || "—"} · v${item.template_version || item.version || "—"}` }));
      if (item.profile_model) primary.appendChild(ui.element("span", { className: "secondary", text: item.profile_model === "growth" ? "成长画像" : "收入画像" }));
      templateCell.appendChild(primary);
      row.appendChild(templateCell);

      ui.appendTextCell(row, triggerLabel(item.trigger_type));

      const totalTasks = countValue(item, ["task_count", "account_count", "total_tasks"], 0);
      const completedTasks = countValue(item, ["completed_task_count", "completed_accounts", "completed_tasks"], 0);
      const failedTasks = countValue(item, ["attention_task_count", "failed_task_count", "failed_accounts", "failed_tasks"], 0);
      const counts = taskCounts(item, totalTasks);
      const publishedTasks = counts ? counts.published : countValue(item, ["published_task_count"], null);
      const tasksCell = ui.element("td");
      tasksCell.appendChild(ui.element("strong", { text: `已发布 ${publishedTasks == null ? "—" : publishedTasks} / ${totalTasks || "—"}` }));
      if (counts) {
        const unfinished = Number(item.unfinished_task_count) || 0;
        if (unfinished) tasksCell.appendChild(ui.element("div", { className: "secondary", text: `${unfinished} 个未结束` }));
        const review = Number(item.review_task_count) || 0;
        if (review) tasksCell.appendChild(ui.element("div", { className: "secondary", text: `${review} 个执行已结束，结果需核实` }));
      } else {
        tasksCell.appendChild(ui.element("div", { className: "secondary", text: `已处理 ${completedTasks}（含无素材或跳过）` }));
      }
      row.appendChild(tasksCell);

      const statusCell = ui.element("td");
      statusCell.appendChild(ui.statusBadge(ui.runLabel(status), ui.statusKind(status)));
      row.appendChild(statusCell);

      const reason = item.result_summary || item.summary || item.message || item.error_message;
      const summary = counts
        ? [ui.runSummary(item), reason].filter(Boolean).join("；") || "—"
        : reason || (totalTasks
          ? `发布明细待同步${failedTasks ? `；${failedTasks} 个失败或待确认` : ""}`
          : "—");
      ui.appendTextCell(row, summary);
      ui.appendTextCell(row, ui.formatTime(item.completed_at || item.finished_at || item.finished_at_utc));

      const actionCell = ui.element("td");
      actionCell.appendChild(ui.element("button", {
        className: "button small",
        text: "查看详情",
        type: "button",
        dataset: { runId: id },
      }));
      if (["queued", "running"].includes(item.status)) {
        const terminate = ui.element("button", {
          className: "button small danger",
          text: state.terminating.has(id) ? "终止中…" : "终止",
          type: "button",
          dataset: { terminateRunId: id },
        });
        terminate.disabled = state.terminating.has(id);
        actionCell.appendChild(terminate);
      }
      row.appendChild(actionCell);
      body.appendChild(row);
    });
  }

  function renderPager() {
    const pages = Math.max(1, Math.ceil(state.total / state.pageSize));
    ui.setText(ui.byId("pageInfo"), `第 ${state.page} / ${pages} 页，共 ${state.total} 条`, "");
    ui.byId("prevPage").disabled = state.page <= 1;
    ui.byId("nextPage").disabled = state.page >= pages;
  }

  function queryValues() {
    return {
      template_id: ui.byId("filterTemplateId").value,
      trigger_type: ui.byId("filterTriggerType").value,
      status: ui.byId("filterStatus").value,
      from: ui.byId("filterFrom").value,
      to: ui.byId("filterTo").value,
      limit: state.pageSize,
      offset: (state.page - 1) * state.pageSize,
    };
  }

  async function loadRuns(options) {
    const quiet = !!(options && options.quiet);
    if (!quiet) setEmpty("正在加载运行记录…");
    try {
      const payload = await ui.api(`${ui.API_BASE}/runs?${ui.queryString(queryValues())}`);
      state.runs = ui.readItems(payload, ["runs", "items"]);
      state.total = Math.max(0, ui.numberValue(payload.total || (payload.pagination && payload.pagination.total), state.runs.length));
      renderRuns();
      renderStats(payload);
      renderPager();
      syncPolling();
    } catch (error) {
      if (!quiet) {
        state.runs = [];
        state.total = 0;
        setEmpty(error.message || "运行记录加载失败。");
        renderStats({});
        renderPager();
        ui.showToast(error.message || "运行记录加载失败", true);
      }
    }
  }

  async function loadTemplates() {
    try {
      const payload = await ui.api(`${ui.API_BASE}/templates?limit=200&offset=0`);
      state.templates = ui.readItems(payload, ["templates", "items"]);
      renderTemplateOptions();
    } catch (_) {
      state.templates = [];
      renderTemplateOptions();
    }
  }

  function detailFact(label, value) {
    const card = ui.element("div", { className: "detail-card" });
    card.appendChild(ui.element("span", { text: label }));
    card.appendChild(ui.element("strong", { text: value == null || value === "" ? "—" : value }));
    return card;
  }

  function safeHttpsUrl(value) {
    try {
      const parsed = new URL(String(value || ""));
      const host = parsed.hostname.toLowerCase();
      const trustedHost = host === "x.com" || host.endsWith(".x.com") || host === "twitter.com" || host.endsWith(".twitter.com");
      return parsed.protocol === "https:" && trustedHost && !parsed.username && !parsed.password && (!parsed.port || parsed.port === "443") ? parsed.href : "";
    } catch (_) {
      return "";
    }
  }

  const PRIVATE_DETAIL_KEYS = new Set([
    "url",
    "media_url",
    "source_media_url",
    "prepared_media_url",
    "material_url",
    "gpu_media_url",
    "credential",
    "credentials",
    "access_token",
    "refresh_token",
  ]);
  const PUBLIC_DETAIL_URL_KEYS = new Set(["publish_url", "post_url", "x_post_url"]);

  function publicDetail(value) {
    if (Array.isArray(value)) return value.map(publicDetail);
    if (!value || typeof value !== "object") return value;
    const result = {};
    Object.entries(value).forEach(([key, item]) => {
      const normalized = String(key).toLowerCase();
      const privateUrl = normalized.endsWith("_url") && !PUBLIC_DETAIL_URL_KEYS.has(normalized);
      if (!PRIVATE_DETAIL_KEYS.has(normalized) && !privateUrl) result[key] = publicDetail(item);
    });
    return result;
  }

  function renderRunTasks(tasks) {
    const body = ui.byId("runTaskRows");
    ui.clear(body);
    if (!tasks.length) {
      const row = ui.element("tr");
      row.appendChild(ui.element("td", { className: "empty", text: "暂无账号任务。", attributes: { colspan: "6" } }));
      body.appendChild(row);
      return;
    }
    tasks.forEach(item => {
      const row = ui.element("tr");
      const accountCell = ui.element("td");
      accountCell.appendChild(ui.element("strong", { text: item.account_display_name || item.account_username || item.account_name || `账号 ${item.account_id || item.source_account_id || "—"}` }));
      accountCell.appendChild(ui.element("div", { className: "secondary mono", text: item.account_id || item.source_account_id || "—" }));
      row.appendChild(accountCell);

      const selection = ui.objectValue(item.selection);
      const dramaSelection = ui.objectValue(selection.drama);
      const materialSelection = ui.objectValue(selection.material);
      const selectionCell = ui.element("td");
      selectionCell.appendChild(ui.element("div", { text: `剧：${dramaSelection.name || dramaSelection.drama_name || item.drama_name || item.series_name || item.series_code || "—"}` }));
      selectionCell.appendChild(ui.element("div", { className: "secondary", text: `素材：${materialSelection.material_id || materialSelection.id || item.material_id || item.resource_id || "—"}` }));
      selectionCell.appendChild(ui.element("div", {className:"secondary", text:window.TagPublishUI.explain(selection.tag_profile)}));
      row.appendChild(selectionCell);

      const directMetrics = ui.objectValue(item.metrics || item.selected_metrics);
      const dramaMetrics = ui.objectValue(dramaSelection.metrics);
      const materialMetrics = ui.objectValue(materialSelection.metrics || directMetrics);
      const metricsCell = ui.element("td");
      const dramaRoas = dramaMetrics.d0_roas == null ? dramaMetrics.roas : dramaMetrics.d0_roas;
      const materialRoas = materialMetrics.d0_roas == null ? materialMetrics.roas : materialMetrics.d0_roas;
      metricsCell.appendChild(ui.element("div", { text: `剧 ROAS ${dramaRoas == null ? "—" : `${ui.formatNumber(dramaRoas)}%`} / 消耗 ${ui.formatNumber(dramaMetrics.spend)}` }));
      metricsCell.appendChild(ui.element("div", { className: "secondary", text: `素材 ROAS ${materialRoas == null ? "—" : `${ui.formatNumber(materialRoas)}%`} / 消耗 ${ui.formatNumber(materialMetrics.spend)}` }));
      row.appendChild(metricsCell);

      const stageCell = ui.element("td");
      const preparedDuration = item.selected_duration_sec == null ? item.prepared_duration_sec : item.selected_duration_sec;
      const prepareFact = item.prepare_status || item.preparation_status || (item.prepared ? `已准备 ${ui.formatNumber(preparedDuration)} 秒` : item.gpu_job_id ? `GPU ${item.gpu_job_id}` : "—");
      stageCell.appendChild(ui.element("div", { text: prepareFact }));
      const queueId = item.execution_queue_id || item.x_queue_id;
      const logId = item.execution_log_id || item.x_log_id;
      const ledgerFacts = [queueId ? `queue ${queueId}` : "", logId ? `log ${logId}` : ""].filter(Boolean).join(" / ");
      stageCell.appendChild(ui.element("div", { className: "secondary", text: item.publish_status || item.remote_status || ledgerFacts || (item.publish_id ? "已取得 X Post ID" : "—") }));
      row.appendChild(stageCell);

      const taskStatus = String(item.status || "").toLowerCase();
      const taskStatusCell = ui.element("td");
      const effectiveStatus = item.display_status || (item.unknown_outcome ? "unknown" : taskStatus);
      const taskLabel = effectiveStatus === "retry_wait" && queueId
        ? "等待发布结果" : (ui.taskCategories[effectiveStatus] || statusLabel(effectiveStatus));
      taskStatusCell.appendChild(ui.statusBadge(taskLabel, ui.statusKind(effectiveStatus)));
      row.appendChild(taskStatusCell);

      const resultCell = ui.element("td");
      const publishId = item.x_post_id || item.post_id || item.publish_id || item.remote_publish_id;
      if (publishId) resultCell.appendChild(ui.element("div", { className: "mono", text: `X Post ID ${publishId}` }));
      const postUrl = safeHttpsUrl(item.x_post_url || item.post_url || item.publish_url);
      if (postUrl) {
        const link = ui.element("a", { text: "打开 X Post", href: postUrl, attributes: { target: "_blank", rel: "noopener noreferrer" } });
        resultCell.appendChild(link);
      }
      const error = item.error_message || item.last_error || item.rejection_reason;
      if (error) resultCell.appendChild(ui.element("div", { className: "secondary", text: error }));
      if (!publishId && !postUrl && !error) resultCell.appendChild(document.createTextNode("—"));
      row.appendChild(resultCell);
      body.appendChild(row);
    });
  }

  function renderEvents(events, metadata = {}) {
    const container = ui.byId("runEvents");
    ui.clear(container);
    const total = Number(metadata.events_total);
    if (metadata.events_has_more === true && Number.isInteger(total) && total > events.length) {
      container.appendChild(ui.element("div", {
        className: "secondary",
        text: `仅显示最近 ${events.length} 条，共 ${total} 条；完整历史保留在审计记录中。`,
      }));
    }
    if (!events.length) {
      container.appendChild(ui.element("div", { className: "secondary", text: "暂无事件。" }));
      return;
    }
    events.forEach(item => {
      const event = ui.element("div", { className: "summary-item" });
      event.appendChild(ui.element("span", { text: ui.formatTime(item.created_at || item.occurred_at || item.timestamp) }));
      event.appendChild(ui.element("strong", { text: item.message || item.event_type || item.type || "事件" }));
      const details = item.details || item.data;
      if (details) event.appendChild(ui.element("div", { className: "secondary", text: typeof details === "string" ? details : JSON.stringify(publicDetail(details)) }));
      container.appendChild(event);
    });
  }

  function openDialog(dialog) {
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
  }

  function detailErrorMessage(error) {
    const labels = {
      x_auto_run_not_found: "运行记录不存在或已不可访问。",
      x_auto_template_not_found: "运行对应的模板版本不存在或已不可访问。",
      invalid_request: "运行详情请求无效。",
    };
    return labels[String(error && error.code || "")] || (error && error.message) || "详情加载失败。";
  }

  async function showRunDetail(id) {
    const request = ++state.detailRequest;
    const dialog = ui.byId("runDetailDialog");
    ui.setText(ui.byId("runDetailTitle"), `运行详情 · ${id}`, "");
    ui.setText(ui.byId("runDetailSubtitle"), "正在加载…", "");
    ui.clear(ui.byId("runDetailFacts"));
    renderRunTasks([]);
    ui.setText(ui.byId("runSnapshot"), "正在加载…", "");
    renderEvents([]);
    if (!dialog.open) openDialog(dialog);
    try {
      const payload = await ui.api(`${ui.API_BASE}/runs/${id}`);
      if (request !== state.detailRequest) return;
      const run = ui.readItem(payload, ["run", "item"]);
      const tasks = ui.readItems(payload, ["tasks", "account_tasks"]);
      const events = ui.readItems(payload, ["events"]);
      ui.setText(ui.byId("runDetailSubtitle"), `${run.template_name || `模板 ${run.template_id || "—"}`} · v${run.template_version || "—"}`, "");
      const facts = ui.byId("runDetailFacts");
      facts.append(
        detailFact("本次选材画像", run.profile_model === "growth" ? "成长画像" : run.profile_model === "revenue" ? "收入画像" : "历史记录"),
        detailFact("触发方式", triggerLabel(run.trigger_type)),
        detailFact("运行状态", ui.runLabel(run.display_status || run.status)),
        detailFact("账号结果", ui.runSummary(run)),
        detailFact("最近实际进展", ui.formatTime(run.last_progress_at_utc)),
        detailFact("计划 / 触发时间", ui.formatTime(run.scheduled_at || run.scheduled_at_utc || run.triggered_at || run.created_at)),
        detailFact("账号任务", `${tasks.length} 个`),
        detailFact("完成时间", ui.formatTime(run.completed_at || run.finished_at || run.finished_at_utc)),
        detailFact("运行 ID", id)
      );
      const candidates = run.candidate_pool_summary;
      if (candidates) {
        const skipped = candidates.skipped_candidates || [];
        facts.appendChild(detailFact("候选剧匹配", `提交 ${candidates.requested_count} 个 ID，匹配 ${candidates.matched_count} 个，跳过 ${skipped.length} 个`));
        for (const item of skipped) {
          facts.appendChild(detailFact(`已跳过 ${item.id}`, item.reason));
        }
      }
      renderRunTasks(tasks);
      const snapshot = run.template_snapshot || run.rule_snapshot || payload.template_snapshot || payload.snapshot || run.config || {
        drama_rule: run.drama_rule,
        material_rule: run.material_rule,
        blacklist_snapshot: run.blacklist_snapshot,
      };
      ui.setText(ui.byId("runSnapshot"), JSON.stringify(publicDetail(snapshot), null, 2), "{}");
      renderEvents(events, payload);
    } catch (error) {
      if (request !== state.detailRequest) return;
      const message = detailErrorMessage(error);
      ui.setText(ui.byId("runDetailSubtitle"), message, "");
      ui.setText(ui.byId("runSnapshot"), "详情加载失败。", "");
      ui.showToast(message, true);
    }
  }

  let submissionTimer;
  async function loadSubmissions() {
    const selected = ui.positiveId(new URLSearchParams(location.search).get("submission_id"));
    const panel = ui.byId("submissionPanel"), rows = ui.byId("submissionRows");
    window.clearTimeout(submissionTimer);
    try {
      const payload = await ui.api(ui.API_BASE + "/submissions" + (selected ? "/" + selected : ""));
      const items = payload.items || [];
      panel.hidden = !items.length;
      rows.replaceChildren();
      for (const item of items) {
        const labels = {queued: "已排队", processing: "正在核对候选池并创建运行", retry: "后台正在重试", rejected: "提交未通过", created: "已创建运行"};
        const name = state.templates.find(template => String(template.id) === String(item.template_id))?.name || `模板 ${item.template_id}`;
        const row = ui.element("p", {text: `#${item.submission_id} · ${name} · ${ui.formatTime(new Date(item.created * 1000).toISOString())} · ${labels[item.state] || item.state}`});
        if (item.message) row.append(document.createTextNode(" · " + item.message));
        if (item.run_id) {
          const link = ui.element("a", {text: "查看运行 " + item.run_id});
          link.href = "?run_id=" + encodeURIComponent(item.run_id);
          row.append(document.createTextNode(" "), link);
        }
        rows.append(row);
      }
      if (items.some(item => ["queued", "processing", "retry"].includes(item.state))) {
        submissionTimer = window.setTimeout(loadSubmissions, 5000);
      }
    } catch (error) {
      if (selected || !panel.hidden) {
        panel.hidden = false;
        rows.textContent = error.message || "暂时无法读取提交进度";
        submissionTimer = window.setTimeout(loadSubmissions, 15000);
      }
    }
  }

  function syncPolling() {
    window.clearTimeout(state.pollTimer);
    const active = state.runs.some(item => ["queued", "scheduled", "running", "filtering", "preparing", "publishing", "reconciling"].includes(String(item.status || "").toLowerCase()));
    if (active) state.pollTimer = window.setTimeout(() => void loadRuns({ quiet: true }), 15000);
  }

  function closeDetail() {
    state.detailRequest += 1;
    const dialog = ui.byId("runDetailDialog");
    if (typeof dialog.close === "function") dialog.close();
    else dialog.removeAttribute("open");
  }

  async function terminateRun(id) {
    if (state.terminating.has(id)) return;
    state.terminating.add(id);
    try {
      const confirmed = await ui.confirmAction({
        title: "终止本次执行",
        message: `确定终止 Run ${id} 吗？将停止剩余队列。已发布内容保留，已提交的发布请求继续核对结果；模板后续定时计划不受影响。`,
        confirmText: "终止执行",
        danger: true,
      });
      if (!confirmed) return;
      renderRuns();
      const result = await ui.api(`${ui.API_BASE}/runs/${id}/terminate`, { method: "POST", body: "{}" });
      ui.showToast(result.message || "本次队列执行已终止");
      await loadRuns({ quiet: true });
    } catch (error) {
      ui.showToast(error.message || "终止失败，请刷新后重试", true);
    } finally {
      state.terminating.delete(id);
      renderRuns();
    }
  }

  function bindEvents() {
    ui.byId("runFilters").addEventListener("submit", event => {
      event.preventDefault();
      state.page = 1;
      void loadRuns();
    });
    ui.byId("resetFilters").addEventListener("click", () => {
      ui.byId("filterTemplateId").value = "";
      ui.byId("filterTriggerType").value = "";
      ui.byId("filterStatus").value = "";
      ui.byId("filterFrom").value = "";
      ui.byId("filterTo").value = "";
      state.page = 1;
      void loadRuns();
    });
    ui.byId("reloadRuns").addEventListener("click", () => void loadRuns());
    ui.byId("reloadRuns").addEventListener("click", loadSubmissions);
    ui.byId("runRows").addEventListener("click", event => {
      const terminate = event.target.closest("button[data-terminate-run-id]");
      if (terminate) {
        const id = ui.positiveId(terminate.dataset.terminateRunId);
        if (id) void terminateRun(id);
        return;
      }
      const button = event.target.closest("button[data-run-id]");
      const id = ui.positiveId(button && button.dataset.runId);
      if (id) void showRunDetail(id);
    });
    ui.byId("prevPage").addEventListener("click", () => {
      if (state.page <= 1) return;
      state.page -= 1;
      void loadRuns();
    });
    ui.byId("nextPage").addEventListener("click", () => {
      if (state.page * state.pageSize >= state.total) return;
      state.page += 1;
      void loadRuns();
    });
    ui.byId("closeRunDetail").addEventListener("click", closeDetail);
    ui.byId("runDetailDialog").addEventListener("cancel", event => {
      event.preventDefault();
      closeDetail();
    });
    window.addEventListener("pagehide", () => window.clearTimeout(state.pollTimer));
    window.addEventListener("pagehide", () => window.clearTimeout(submissionTimer));
  }

  void ui.initShell({
    activeKey: "xAutoPublishRuns",
    onReady: async () => {
      bindEvents();
      const params = new URLSearchParams(location.search);
      const templateFilter = ui.positiveId(params.get("template_id"));
      const directRunId = ui.positiveId(params.get("run_id"));
      await loadTemplates();
      void loadSubmissions();
      if (templateFilter) ui.byId("filterTemplateId").value = templateFilter;
      await loadRuns();
      if (directRunId) void showRunDetail(directRunId);
    },
  });
})();
