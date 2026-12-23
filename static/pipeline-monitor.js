(function () {
  "use strict";
  const $ = id => document.getElementById(id);
  const CHANNELS = { x: "X", fb: "Facebook", tt: "TikTok", youtube: "YouTube" };
  const STAGES = { prepare: "制作", publish: "发布" };
  const HOSTS = { "cpu-main": "CPU 服务器", "hk-gpu": "香港 GPU", "cos-cloud": "COS 云端" };
  // Symmetric public limits verified for these nodes on 2026-12-13. Do not infer a new node's limit.
  const BANDWIDTH_LIMIT_MBPS = new Map([["cpu-main", 200], ["hk-gpu", 200], ["hk-gpu-02", 200]]);
  const STATES = { queued: "排队中", pending: "排队中", running: "执行中", preparing: "制作中", publishing: "发布中", ready: "已就绪", completed: "制作完成", published: "发布成功", failed: "失败", unknown: "结果待核对", backlog_paused: "历史积压暂停", available: "正常", healthy: "正常", unavailable: "采集失败", offline: "离线", stale: "数据延迟", idle: "空闲", busy: "执行中", draining: "排空中", legacy_running: "原流程执行中" };
  const PHASES = { download: "下载素材", probe: "校验素材", render: "制作渲染", upload_artifact: "保存成片", prepare: "制作", upload: "上传平台", media_uploading: "上传平台", processing: "平台处理", post_creating: "创建帖子", publish: "发布", reconcile: "核对回执", complete: "完成" };
  Object.assign(STATES, { waiting: "待执行", executing: "执行中", scheduled: "预约中", blocked: "受阻", paused: "历史暂停", closed: "已取消/策略关闭" });
  Object.assign(PHASES, { artifact_upload: "成片传输", artifact_transfer: "成片传输", platform_submit: "平台提交", publish_initialize: "平台提交", platform_upload: "平台上传", platform_processing: "平台处理", platform_confirmation_wait: "平台确认等待", queue: "排队", create_post: "创建帖子", completed: "完成" });
  const IDLE_REASONS = { no_eligible_task: "暂无到期可领取任务", capacity_limit: "已达到本机当前容量", account_busy: "相关账号正在执行或等待核对", channel_limit: "已达到渠道并发上限", global_publish_limit: "已达到全局发布上限", capability_unavailable: "待办所需能力与本机不匹配", channel_disabled: "渠道尚未启用新接单", node_offline: "节点心跳未就绪", draining: "停止接单，等待在途结束", worker_busy: "当前进程已有任务", account_ordering: "等待同账号前序任务", cooldown: "平台限流冷却中", awaiting_assignment: "等待调度" };
  Object.assign(IDLE_REASONS, { draining: "已停止新领取，无在途任务，等待退出", draining_busy: "已停止新领取，当前任务完成后退出", heartbeat_stale_with_task: "心跳已过期，任务尚未结束，请核对进程状态" });
  const e = value => String(value == null ? "" : value).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const number = value => value == null || value === "" || !Number.isFinite(Number(value)) ? "—" : Number(value).toLocaleString("zh-CN", { maximumFractionDigits: 1 });
  function duration(value) { if (value == null || value === "" || !Number.isFinite(Number(value))) return "—"; const seconds = Math.max(0, Number(value)); return seconds < 60 ? `${Math.round(seconds)}秒` : seconds < 3600 ? `${(seconds / 60).toFixed(1)}分` : `${(seconds / 3600).toFixed(1)}小时`; }
  const timezone = () => $("pmTimezone")?.value === "UTC" ? "UTC" : "Asia/Shanghai";
  const zoneLabel = () => timezone() === "UTC" ? "UTC" : "北京时间";
  const products = { dramawave: "DramaWave", mobo: "Mobo" };
  const familyLabel = name => name === "promotion" ? "推广任务" : name || "";
  function time(value) { const stamp = value ? new Date(value) : null; return stamp && Number.isFinite(stamp.getTime()) ? stamp.toLocaleString("zh-CN", { timeZone: timezone(), month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }) : "—"; }
  const badge = state => `<span class="pm-badge ${e(String(state || "").replace(/[^a-z_]/g, ""))}">${e(STATES[state] || state || "—")}</span>`;
  function detailUrl(value) { try { const url = new URL(value, location.origin); return value && url.origin === location.origin && /^\/[a-z0-9][a-z0-9_./-]*\.html$/i.test(url.pathname) ? url.pathname + url.search + url.hash : ""; } catch (_) { return ""; } }
  function notice(id, message) { $(id).textContent = message || ""; $(id).hidden = !message; }
  let auth = null, cursor = "", nextCursor = "", history = [], latestCapacity = null, capacity = null, capacityBusy = false, timer = null, enrollmentText = "", enrollmentTimer = null;
  const SUMMARY_MAX_AGE_MS = 60000;
  const LIVE_SUMMARY_KEYS = ["waiting", "executing", "scheduled", "abnormal", "backlog_paused", "throughput_per_hour", "oldest_pending_seconds", "waiting_selection"];
  let summarySnapshot = null, summaryFailed = false, summaryFreshness = "";
  const snapshotLabels = {};
  function snapshotLabel(view, text, failed = false) {
    if (text != null) snapshotLabels[view] = text;
    const id = { summary: "pmWindowLabel", workers: "pmWorkerWindowLabel" }[view];
    if (id && $(id)) $(id).textContent = (snapshotLabels[view] || "尚未取得统计快照") + (failed ? " · 刷新失败，保留旧数据" : "");
  }
  async function api(path, options) {
    const response = await fetch(path, Object.assign({ credentials: "same-origin", cache: "no-store", headers: { "Content-Type": "application/json" } }, options || {}));
    if (response.status === 401) endSession();
    if ([401, 403].includes(response.status)) throw Object.assign(new Error(response.status === 401 ? "登录已过期，请重新登录。" : "暂无访问权限，请刷新确认。"), { status: response.status });
    let data; try { data = await response.json(); } catch (_) { throw new Error("服务返回异常，请稍后刷新。"); }
    if (!response.ok) { const error = new Error(data.message || (response.status === 401 ? "登录已过期，请重新登录。" : "数据暂不可用，请稍后刷新。")); error.status = response.status; throw error; }
    if (response.headers?.get("X-AI-Stale") === "true") data.meta = { ...data.meta, offload_cache_stale: true };
    return data;
  }
  function filters(tasks) { const values = { window: $("pmWindow").value, channel: $("pmChannel").value, timezone: timezone() === "UTC" ? "UTC" : "", product: $("pmProduct")?.value || "" }; if (tasks) Object.assign(values, { stage: $("pmStage").value, status: $("pmStatus").value, host_id: $("pmHost").value, cursor, limit: "50" }); return new URLSearchParams(Object.entries(values).filter(([, v]) => v !== "")).toString(); }
  function totals(data, expired = false) {
    const t = data.totals || {};
    $("pmTotals").innerHTML = [["waiting", "待执行", ""], ["executing", "执行中", ""], ["scheduled", "预约中", ""], ["abnormal", "异常", "alert"], ["prepared", "制作完成", ""], ["published", "发布成功", "accent"], ["backlog_paused", "历史积压暂停", "alert"]].map(([key, label, style]) => `<article class="pm-stat ${style}" data-stat-key="${key}"><span class="pm-stat-label">${label}${expired && ["prepared", "published"].includes(key) ? " · 历史快照" : ""}</span><div class="pm-stat-value">${number(t[key])}</div></article>`).join("");
  }
  function abnormalDetails(row) {
    const labels = { failed: "失败", unknown: "待核对", held: "暂停或限制", blocked_by_unknown: "等待异常账号核对", worker_offline: "执行器失联", repeated_claim: "反复领取未推进", schedule_missing: "预约时间缺失", identity_missing: "账号身份缺失" };
    return Object.entries(row.abnormal_reasons || {}).filter(([, count]) => count > 0).map(([reason, count]) => `<small>${e(labels[reason] || row.reason_labels?.[reason] || "其他异常")} ${number(count)}</small>`).join("");
  }
  // Keep headers and cells in the same asset so cached HTML cannot swap
  // successful completions with unresolved or failed work after an update.
  const CHANNEL_COLUMNS = [
    { key: "scheduled", label: "预约中", cell: row => number(row.scheduled) },
    { key: "waiting", label: "待执行", title: "已到期、等待选材或调度执行的任务", cell: row => `${number(row.waiting)}${row.waiting_selection > 0 ? `<small>等待选材 ${number(row.waiting_selection)}</small>` : ""}` },
    { key: "executing", label: "执行中", cell: row => number(row.executing) },
    { key: "completed", label: "已完成", cell: row => `<strong>${number(row.completed)}</strong>${row.promotion_completed ? `<small>含推广任务 ${number(row.promotion_completed)}</small>` : ""}` },
    { key: "abnormal", label: "范围内异常", title: "仅统计所选时间范围内仍未解决的异常，原因明细采用相同范围", cell: row => `${number(row.abnormal)}${abnormalDetails(row)}` },
    { key: "throughput_per_hour", label: "吞吐", title: "最近 1 小时成功完成数（条/小时）", cell: row => number(row.throughput_per_hour) },
    { key: "avg_duration_seconds", label: "平均耗时", cell: row => duration(row.avg_duration_seconds) },
    { key: "oldest_pending_seconds", label: "最老等待", title: "已到期且待执行任务的最长等待时间", cell: row => `${duration(row.oldest_pending_seconds)}${row.backlog_paused ? `<small>历史暂停 ${number(row.backlog_paused)}</small>` : ""}` },
  ];
  function summaryExpiryReason() {
    if (summaryFailed) return "刷新失败";
    if (!summarySnapshot) return "尚未取得成功快照";
    if (summarySnapshot.meta?.offload_cache_stale) return "刷新失败，服务返回旧缓存";
    const generated = Date.parse(summarySnapshot.generated_at);
    if (!Number.isFinite(generated)) return "快照更新时间缺失";
    return Date.now() - generated > SUMMARY_MAX_AGE_MS ? "超过 60 秒未更新" : "";
  }
  function renderSummary(data) {
    summarySnapshot = data; summaryFailed = false;
    renderSummarySnapshot();
  }
  function checkSummaryFreshness() {
    if ((summarySnapshot || summaryFailed) && summaryExpiryReason() !== summaryFreshness) renderSummarySnapshot();
  }
  function renderSummarySnapshot() {
    const reason = summaryExpiryReason(), expired = !!reason;
    summaryFreshness = reason;
    const lastUpdate = Number.isFinite(Date.parse(summarySnapshot?.generated_at)) ? time(summarySnapshot.generated_at) + "（" + zoneLabel() + "）" : "尚无可核实的成功更新时间";
    notice("pmSummaryStale", expired ? `渠道汇总数据已过期：${reason}。最后成功更新：${lastUpdate}。执行中、待执行等实时计数暂不可用，显示“—”；完成数及耗时仅保留历史快照，不代表当前状态。服务器心跳独立更新。` : "");
    $("pmUpdated").textContent = expired ? `数据已过期 · 最后成功更新：${lastUpdate}` : `汇总更新于 ${lastUpdate}`;
    $("pmLiveDot").classList.toggle("stale", expired || !!summarySnapshot?.stale);
    if (!summarySnapshot) { totals({}); snapshotLabel("summary", "数据已过期 · 尚无成功快照"); return; }
    const mask = row => ({ ...row, ...Object.fromEntries(LIVE_SUMMARY_KEYS.map(key => [key, null])), abnormal_reasons: {} });
    const data = expired ? { ...summarySnapshot, totals: mask(summarySnapshot.totals), channels: (summarySnapshot.channels || []).map(mask), sources: (summarySnapshot.sources || []).map(source => ({ ...source, state: "stale" })) } : summarySnapshot;
    totals(data, expired);
    renderFbSupport(expired ? null : data.fb_support);
    $("pmScope").textContent = data.scope === "all" ? "全站任务" : "我的任务";
    $("pmTaskScope").textContent = data.scope === "all" ? "显示获准渠道的全站任务；保留原账号、素材与发布回执。" : "仅显示当前登录用户在获准渠道内的任务。";
    const allowed = Array.isArray(data.allowed_channels) ? data.allowed_channels : [];
    const selected = $("pmChannel").value;
    $("pmChannel").innerHTML = '<option value="">全部可见渠道</option>' + allowed.filter(c => CHANNELS[c]).map(c => `<option value="${c}">${CHANNELS[c]}</option>`).join("");
    $("pmChannel").value = allowed.includes(selected) ? selected : "";
    const warnings = (data.warnings || []).map(v => typeof v === "string" ? v : v.message || v.code || "").filter(Boolean);
    if (data.queue_state_version !== 1) warnings.unshift("任务分类数据尚未更新，四类计数暂显示为 —。");
    if (data.stale) warnings.unshift("采集数据有延迟，以下保留最近一次可用快照。");
    notice("pmWarnings", [...new Set(warnings)].join("；"));
    const windowLabel = data.window?.start && data.window?.end ? `${time(data.window.start)} — ${time(data.window.end)} · ${zoneLabel()}` : $("pmWindow").selectedOptions[0].textContent;
    snapshotLabel("summary", expired ? `数据已过期 · 历史快照 ${windowLabel}` : windowLabel);
    const channelRows = $("pmChannelRows");
    channelRows.closest("table").querySelector("thead tr").innerHTML = '<th>渠道 / 阶段</th>' + CHANNEL_COLUMNS.map(column => `<th data-column="${column.key}"${column.title ? ` title="${e(column.title)}"` : ""}>${column.label}</th>`).join("");
    channelRows.innerHTML = (data.channels || []).map(row => `<tr><td><span class="pm-channel"><b class="pm-channel-icon">${e({ x: "X", fb: "FB", tt: "TT", youtube: "YT" }[row.channel] || "·")}</b><span><strong>${e(CHANNELS[row.channel] || row.channel)}</strong><small>${e(STAGES[row.stage] || row.stage)}</small></span></span></td>${CHANNEL_COLUMNS.map(column => `<td data-column="${column.key}">${column.cell(row)}</td>`).join("")}</tr>`).join("") || '<tr><td colspan="9" class="pm-empty">当前范围暂无可见的渠道任务数据</td></tr>';
    $("pmSources").innerHTML = (data.sources || []).map(row => `<div class="pm-source"><strong>${e(CHANNELS[row.channel] || row.channel)}</strong><span>${e(familyLabel(row.family))}</span>${badge(row.state)}<span title="采集时间">${e(time(row.collected_at))}</span>${row.error_code ? `<span>${e(row.error_code)}</span>` : ""}</div>`).join("") || '<p class="pm-muted">尚无采集状态，等待采集器上报。</p>';
    $("pmEfficiencyRows").innerHTML = (data.channels || []).map(row => { const phases = (data.efficiency || []).filter(p => p.channel === row.channel && p.stage === row.stage); return `<tr><td>${e(CHANNELS[row.channel])} · ${e(STAGES[row.stage])}</td><td>${row.success_rate == null ? "未记录" : number(row.success_rate * 100) + "%"}</td><td>${number(row.throughput_per_hour)}</td>${["download", "render", "artifact_transfer", "platform_submit", "platform_upload", "platform_processing", "platform_confirmation_wait", "queue"].map(phase => { const timing = phases.find(p => p.phase === phase); return `<td>${timing?.samples ? `${duration(timing.p50_seconds)} / ${duration(timing.p95_seconds)}<small>${number(timing.samples)} 个样本</small>` : timing?.applicable === false ? "不适用" : "未记录"}</td>`; }).join("")}</tr>`; }).join("") || '<tr><td colspan="11" class="pm-empty">暂无已完成的计时样本</td></tr>';
  }
  function renderFbSupport(data) {
    const panel = $("pmFbSupport");
    if (!panel) return;
    panel.hidden = !data;
    if (!data) { panel.innerHTML = ""; return; }
    const progress = data.progress || {};
    const count = key => progress[key] == null ? "未知" : number(progress[key]);
    panel.innerHTML = `<div class="pm-section-head"><div><h2>Facebook 发布准备 ${badge(!data.available ? "unavailable" : data.ok ? "healthy" : "blocked")}</h2><p class="pm-muted">全站视频任务 · 每分钟检查 · 最近检查 ${e(time(data.collected_at))}</p></div></div><div class="pm-sources" style="display:grid;gap:8px">`
      + (data.alerts || []).map(message => `<p class="pm-notice error" role="alert">${e(message)}</p>`).join("")
      + (data.available ? `<p>${(data.services || []).map(service => `${e(service.name)}：${service.ok ? "正常" : "异常"}`).join(" · ")}</p><p>到期待短链 ${count("due_pending")} · 持续超过 5 分钟 ${count("overdue_pending")} · 最长观察等待 ${duration(progress.oldest_pending_seconds)}</p><p>未来预约 ${count("future_scheduled")} · 平台处理中 ${count("platform_processing")} · 发布执行中 ${count("executing")} · 结果待核对 ${count("outcome_unknown")} · 暂停核对 ${count("held")}</p>` : "")
      + '<p class="pm-muted">积压提示仅统计已到期、素材就绪且持续等待短链的任务。未来预约、平台处理中和结果待核对分别显示。</p></div>';
  }
  function meter(label, value, text, title) {
    const valid = value != null && Number.isFinite(Number(value));
    const display = text ?? (valid ? `${number(value)}%` : "—");
    const width = valid ? Math.max(0, Math.min(100, Number(value))) : 0;
    return `<div${title ? ` title="${e(title)}"` : ""}><div class="pm-resource-head"><span>${e(label)}</span><b>${e(display)}</b></div><div class="pm-meter"><span style="width:${width}%"></span></div></div>`;
  }
  function memory(used, total) { return { percent: used != null && total > 0 ? used / total * 100 : null, text: used != null && total > 0 ? `${(used / 1073741824).toFixed(1)} / ${(total / 1073741824).toFixed(1)} GB` : "—" }; }
  function renderWorkerStage(stage) {
    const busy = stage.busy_workers, alive = stage.alive_workers;
    const idle = stage.idle_workers;
    // Older monitor DTOs already classify fresh workers exclusively. Infer the
    // omitted draining count only when the complete count set is consistent.
    const inferred = [busy, idle, alive].every(v => Number.isInteger(v) && v >= 0) && alive >= busy + idle ? alive - busy - idle : null;
    const draining = stage.draining_workers == null || stage.draining_workers === inferred ? inferred : null;
    const notes = [];
    if (stage.min_pending != null) {
      const reasons = {cos_below_min_pending:"低于接单阈值", higher_priority_slot:"GPU 或 CPU 有可用制作槽",
        cos_queue_unavailable:"云端队列暂不可用", capacity_limit:"已达到并发上限", node_offline:"节点离线",
        no_eligible_task:"暂无可领取任务", awaiting_assignment:"等待分配", account_busy:"任务资源占用"};
      const reason = stage.max_workers === 0 ? "已停止接单" : reasons[stage.admission_reason] || stage.admission_reason || "可接单";
      notes.push(`可领取 ${number(stage.eligible_pending)} 条，最低 ${number(stage.min_pending)} 条，执行中 ${number(stage.active_jobs)} 条。${reason}`);
    }
    if (draining > 0) notes.push(`${number(draining)} 个排空进程已停止新领取，无在途任务，等待退出。`);
    if (stage.draining_busy_workers > 0) notes.push(`${number(stage.draining_busy_workers)} 个忙碌进程已停止新领取，当前任务完成后退出。`);
    if (Number.isFinite(busy) && Number.isFinite(stage.max_workers) && busy > stage.max_workers) notes.push(`自然排空：当前 ${number(busy)} 个任务继续完成，目标并发 ${number(stage.max_workers)}，暂不补充任务。`);
    else if (stage.max_workers === 0 && !notes.length) notes.push("已停止新领取。");
    return `<div class="pm-worker-stage" data-worker-stage="${e(stage.stage)}"><div><small>执行阶段</small><b>${e(STAGES[stage.stage] || stage.stage)}</b></div><div><small>当前目标 / 上限 · ${stage.scaling_mode === "manual" ? "手动" : "自动"}</small><b>${number(stage.max_workers)} / ${number(stage.ceiling)}</b></div><div><small>忙碌 / 空闲 / 排空 / 存活</small><b>${number(busy)} / ${number(idle)} / ${number(draining)} / ${number(alive)}</b></div><div><small>今日完成</small><b>${number(stage.completed_today)}</b></div><div><small>最近 1 小时</small><b>${number(stage.throughput_per_hour)} 条</b></div>${notes.length ? `<div class="pm-worker-draining">${e(notes.join(" "))}</div>` : ""}</div>`;
  }
  function processReason(process) {
    if (process.status === "offline") return IDLE_REASONS.heartbeat_stale_with_task;
    if (process.status === "draining") return IDLE_REASONS.draining;
    if (process.status === "busy" && process.draining) return IDLE_REASONS.draining_busy;
    return IDLE_REASONS[process.idle_reason] || process.idle_reason || (process.status === "busy" ? "正在处理任务" : "未上报等待原因");
  }
  function diskMeter(label, used, total, percent) {
    const text = used != null && total > 0 && percent != null
      ? `${number(used / 2 ** 30)} / ${number(total / 2 ** 30)} GiB · ${number(percent)}%` : "—";
    return meter(label, percent, text);
  }
  function bandwidth(bps) {
    if (!Number.isFinite(bps) || bps < 0) return "—";
    if (bps === 0) return "0 Mbps";
    if (bps < 1000) return `${number(bps)} bps`;
    if (bps < 1e6) return `${number(bps / 1000)} Kbps`;
    return `${number(bps / 1e6)} Mbps`;
  }
  function bandwidthMeter(label, bps, limitMbps) {
    if (!Number.isFinite(bps) || bps < 0) return meter(label, null, "—", "暂无有效的网卡速率");
    const speed = bandwidth(bps);
    if (!(limitMbps > 0)) return meter(label, null, speed, "带宽上限未知，仅显示网卡平均速率");
    const percent = bps / (limitMbps * 1e6) * 100;
    const text = percent > 0 && percent < 0.1 ? "<0.1%" : null;
    return meter(label, percent, text, `网卡平均速率 ${speed} / 公网上限 ${limitMbps} Mbps。网卡可能包含内网流量，占比为估算值。`);
  }
  function workerResources(host, assist, staleCache) {
    const ram = memory(host.memory_used_bytes, host.memory_total_bytes);
    const cells = [meter(assist ? "所在服务器 CPU 使用率" : "CPU 使用率", host.cpu_percent),
      meter(assist ? "所在服务器内存" : "内存", ram.percent, ram.text)];
    const showGpu = !assist && (host.gpu_count > 0 || host.gpu_memory_total_bytes > 0);
    if (showGpu) {
      const vram = memory(host.gpu_memory_used_bytes, host.gpu_memory_total_bytes);
      cells.push(meter("GPU 运算使用率", host.gpu_percent), meter("显存", vram.percent, vram.text),
        meter("视频编码器使用率", host.encoder_percent));
    }
    const fresh = !host.stale && !staleCache && Date.now() - Date.parse(host.last_seen_at) <= 45000;
    const io = fresh ? host : {};
    cells.push(diskMeter("系统盘", io.root_disk_used_bytes, io.root_disk_total_bytes, io.root_disk_percent));
    if (host.data_disk_total_bytes != null) {
      cells.push(diskMeter("任务数据盘", io.data_disk_used_bytes, io.data_disk_total_bytes, io.data_disk_percent));
    }
    const limit = BANDWIDTH_LIMIT_MBPS.get(host.host_id);
    const rx = bandwidthMeter("下行带宽", io.network_rx_bps, limit);
    const tx = bandwidthMeter("上行带宽", io.network_tx_bps, limit);
    cells.push(`<div style="grid-column:1/-1;display:grid;grid-template-columns:inherit;column-gap:inherit">${rx}${tx}</div>`);
    if (showGpu) cells.push('<div class="pm-hint pm-muted" style="grid-column:1/-1">GPU 运算与视频编码器分别统计；判断制作负载需同时查看这两项和 CPU。</div>');
    return cells.join("");
  }
  function renderWorkers(data) {
    snapshotLabel("workers", `全部产品与渠道 · 调度服务器今日完成截至 ${time(data.generated_at)}（${zoneLabel()}）`);
    const selectedHost = $("pmHost").value;
    (data.items || []).forEach(host => { HOSTS[host.host_id] = host.host_id === "hk-cpu-assist" ? "香港 CPU 辅助制作" : host.label || HOSTS[host.host_id] || host.host_id; });
    $("pmHost").innerHTML = '<option value="">全部服务器</option>' + (data.items || []).map(host => `<option value="${e(host.host_id)}">${e(HOSTS[host.host_id])}</option>`).join("");
    $("pmHost").value = (data.items || []).some(h => h.host_id === selectedHost) ? selectedHost : "";
    $("pmWorkers").innerHTML = (data.items || []).map(host => { const assist = host.host_id === "hk-cpu-assist"; return `<article class="pm-worker" data-worker-host="${e(host.host_id)}"><div class="pm-worker-head"><div class="pm-worker-title"><span class="pm-server-icon">${host.host_id === "cos-cloud" ? "COS" : (!assist && (host.gpu_count > 0 || host.gpu_memory_total_bytes > 0)) ? "GPU" : "CPU"}</span><h2>${e(HOSTS[host.host_id] || host.label || host.host_id)}</h2></div>${badge(host.stale ? "stale" : "healthy")}</div><div class="pm-worker-resources" ${host.host_id === "cos-cloud" ? "hidden" : ""}>${host.host_id === "cos-cloud" ? "" : workerResources(host, assist, data.meta?.offload_cache_stale)}</div>${assist ? '<div class="pm-worker-foot">与“香港 GPU”共用一台服务器；上方为整机负载。此进程仅用 CPU 制作，最多占用 6 核，不承担发布。</div>' : ""}${(host.stages || []).map(renderWorkerStage).join("")}<div class="pm-worker-foot">最近心跳 ${e(time(host.last_seen_at))} · ${host.stale ? "心跳延迟，进程数可能不是当前值" : "进程状态来自心跳；完成数来自任务回执"}</div></article>`; }).join("") || '<div class="pm-panel pm-empty">尚未收到服务器心跳；不会将缺失数据视为零进程。</div>';
    const currentProcesses = (data.processes || []).filter(process => process.status !== "offline" || process.current_task_id != null || process.current_source_key);
    $("pmProcessRows").innerHTML = currentProcesses.map(process => `<tr><td><strong>${e(HOSTS[process.host_id] || process.host_id)}</strong><small>${e(process.worker_id)}${process.pid == null ? "" : ` · PID ${e(process.pid)}`}</small></td><td>${e(STAGES[process.stage] || process.stage)}<small>${badge(process.status)}${process.status === "busy" && process.draining ? ' <span class="pm-badge draining">停止新领取</span>' : ""}</small></td><td>${e(process.current_source_key || process.current_task_id || "—")}${process.channel ? `<small>${e(CHANNELS[process.channel] || process.channel)}</small>` : ""}</td><td>${e(PHASES[process.phase] || process.phase || "—")}</td><td>${duration(process.elapsed_seconds)}</td><td>${e(time(process.last_seen_at))}</td><td>${e(processReason(process))}</td></tr>`).join("") || `<tr><td colspan="7" class="pm-empty">${e(data.visibility_message || "暂无有新鲜心跳或未结束任务的进程")}</td></tr>`;
    if (auth?.user?.is_admin && data.capacity && !denied.has("capacity")) renderCapacity(data.capacity);
    else if (!data.capacity) clearCapacity();
  }
  function clearCapacity() {
    capacity = latestCapacity = null;
    $("pmCapacityForms").replaceChildren();
    $("pmCapacitySection").hidden = true;
    $("pmEnrollOpen").hidden = $("pmEnrollSection").hidden = true;
    clearEnrollment();
  }
  const rowKey = form => form.id || JSON.stringify([form.dataset.host, form.dataset.stage]);
  function renderCapacity(value, savedForm) {
    if (denied.has("capacity") || !auth?.authenticated) return;
    if (!savedForm && capacityBusy) return;
    if (latestCapacity && Number(value.version) < Number(latestCapacity.version)) return;
    latestCapacity = value;
    const root = $("pmCapacityForms");
    if (!savedForm && capacity?.version === value.version && root.contains(document.activeElement)) return;
    const drafts = new Map();
    for (const form of root.querySelectorAll("form[data-edited]")) {
      if (form !== savedForm) drafts.set(rowKey(form), form);
    }
    capacity = value;
    $("pmCapacitySection").hidden = false;
    $("pmEnrollOpen").hidden = false;
    $("pmCapacityVersion").textContent = `配置版本 ${number(value.version)}`;
    $("pmCapacityForms").innerHTML = `<div class="pm-capacity-grid">${(value.hosts || []).map((row, i) => `<form class="pm-capacity-row" data-host="${e(row.host_id)}" data-stage="${e(row.stage)}"><label for="pmCap${i}">${e(HOSTS[row.host_id] || row.host_id)} · ${e(STAGES[row.stage] || row.stage)}<small class="pm-muted"> ${row.scaling_mode === "manual" ? "手动" : "自动"} · 当前目标 ${number(row.max_workers)}，${row.scaling_mode === "manual" ? "保存后按此并发接单" : "并发上限"}</small></label><input id="pmCap${i}" name="max_workers" type="number" min="0" ${row.host_id === "cos-cloud" && row.stage === "prepare" ? "" : 'max="64"'} step="1" value="${e(row.ceiling)}" required aria-label="${e(HOSTS[row.host_id] || row.host_id)}${e(STAGES[row.stage])}并发上限">${row.host_id === "cos-cloud" ? `<label>并发模式<select name="scaling_mode"><option value="manual" ${row.scaling_mode === "manual" ? "selected" : ""}>手动</option><option value="auto" ${row.scaling_mode === "auto" ? "selected" : ""}>自动</option></select></label><label>最低待制作数<input name="min_pending" type="number" min="0" step="1" value="${e(row.min_pending)}" required></label>` : ""}<button class="pm-button" type="submit">保存</button><button class="pm-button" type="submit" data-drain="true">停止接单</button></form>`).join("")}</div><form id="pmGlobalCapacity" class="pm-capacity-platforms"><label>发布总并发<input name="global_publish_limit" type="number" min="1" step="1" value="${e(value.global_publish_limit)}" required></label>${Object.keys(CHANNELS).map(c => `<label>${CHANNELS[c]} 发布上限<input name="channel_${c}" type="number" min="1" max="64" step="1" value="${e(value.channel_limits?.[c])}" required></label>`).join("")}<button class="pm-button primary" type="submit">保存发布限制</button></form>`;
    for (const form of root.querySelectorAll("form")) {
      form.dataset.version = String(value.version);
      const draft = drafts.get(rowKey(form));
      if (!draft) continue;
      drafts.delete(rowKey(form));
      form.replaceWith(draft);
      updateEdit(draft);
    }
    for (const draft of drafts.values()) {
      root.append(draft);
      updateEdit(draft, true);
    }
  }
  function updateEdit(form, removed = false) {
    form.dataset.edited = "yes";
    const conflict = removed || form.dataset.version !== String(capacity.version);
    let note = form.querySelector("[data-draft]");
    if (!note) {
      note = document.createElement("span");
      note.dataset.draft = "";
      note.setAttribute("role", "status");
      form.append(note);
    }
    note.textContent = removed ? "配置行已移除，草稿仅供核对。" : conflict ? "版本已变更，草稿保留。请核对后重新编辑。" : "尚未保存 ";
    const reset = document.createElement("button");
    reset.type = "button"; reset.className = "pm-button"; reset.textContent = "丢弃本行修改";
    reset.onclick = () => { if (!capacityBusy && latestCapacity) renderCapacity(latestCapacity, form); };
    note.append(reset);
    form.querySelectorAll("button[type=submit]").forEach(b => b.disabled = conflict);
  }
  function renderTasks(data) {
    nextCursor = data.next_cursor || "";
    $("pmPrev").disabled = !history.length; $("pmNext").disabled = !nextCursor;
    $("pmTaskCount").textContent = `共 ${number(data.total)} 条 · 每页最多 50 条`;
    $("pmTaskRows").innerHTML = (data.items || []).map(row => { const url = detailUrl(row.detail_url), title = row.source_id || row.id || row.source_key || "—"; return `<tr><td>${url ? `<a class="pm-id" href="${e(url)}">${e(title)}</a>` : `<strong class="pm-id">${e(title)}</strong>`}<small>${e(CHANNELS[row.channel] || row.channel)} · ${e(familyLabel(row.source_family))} · ${e(products[row.product] || "产品待核对")}</small></td><td>${e(row.account_label || "—")}<small>${e(row.owner_name || "归属未确认")}</small></td><td>${e(STAGES[row.stage] || row.stage)}<small>${badge(row.effective_state || row.status)}<span class="pm-muted"> · 原状态 ${e(row.status)}</span></small></td><td>${e(row.source_family === "promotion" ? "独立推广" : HOSTS[row.host_id] || row.host_id || "尚未分配")}<small>${e(row.worker_id || "")}</small></td><td>${e(time(row.created_at))}<small>${row.published_at ? "发布 " + e(time(row.published_at)) : "开始 " + e(time(row.started_at))}</small></td><td>${duration(row.wait_seconds)} / ${duration(row.duration_seconds)}</td><td>${e(row.effective_reason || row.error_message || (row.status === "unknown" ? "等待平台结果核对，不自动重发" : row.status === "backlog_paused" ? "历史积压暂停，保留原任务" : "—"))}${(row.effective_code || row.error_code) ? `<small>${e(row.effective_code || row.error_code)}</small>` : ""}</td></tr>`; }).join("") || '<tr><td colspan="7" class="pm-empty">当前筛选没有可见任务</td></tr>';
  }
  const names = {summary:"渠道汇总", workers:"服务器统计", tasks:"任务明细", capacity:"容量设置"};
  const loading = new Map(), snapshots = new Map(), errors = new Map(), denied = new Set();
  function clearView(view) {
    snapshots.delete(view);
    if (view === "tasks") {
      nextCursor = "";
      $("pmTaskRows").replaceChildren();
      $("pmTaskCount").textContent = "正在读取…";
      $("pmPrev").disabled = !history.length;
      $("pmNext").disabled = true;
    } else if (view === "workers") {
      $("pmWorkers").replaceChildren();
      $("pmProcessRows").replaceChildren();
      snapshotLabel(view, "正在读取服务器信息…");
    } else if (view === "summary") {
      summarySnapshot = null; summaryFailed = false; summaryFreshness = "";
      for (const id of ["pmChannelRows","pmEfficiencyRows","pmSources","pmFbSupport"]) $(id).replaceChildren();
      $("pmFbSupport").hidden = true;
      notice("pmWarnings",""); notice("pmSummaryStale","");
      snapshotLabel(view, "正在读取渠道汇总…");
      $("pmUpdated").textContent = "正在读取…";
      totals({});
    }
  }
  function showErrors() {
    notice("pmError", [...errors.values()].join(" · "));
    if (errors.size) $("pmLiveDot").classList.add("stale");
  }
  function deny(view) {
    denied.add(view);
    clearView(view);
    if (view === "capacity" || view === "workers") clearCapacity();
    if (view === "workers") {
      $("pmHost").replaceChildren(new Option("全部服务器",""));
      $("pmHost").disabled = true;
    }
    if (view === "tasks") {
      history = []; cursor = "";
      $("pmPrev").disabled = true;
      $("pmTaskCount").textContent = "无权查看任务";
    } else if (view !== "capacity") snapshotLabel(view, "权限已变化");
    errors.set(view, names[view] + "暂无权限，请刷新页面确认。");
    showErrors();
  }
  function endSession() {
    if (!auth?.authenticated) return;
    auth = null;
    clearInterval(timer);
    for (const entry of loading.values()) entry.controller.abort();
    loading.clear();
    for (const key of ["tasks","workers","summary"]) clearView(key);
    clearCapacity(); errors.clear(); showErrors();
    window.dispatchEvent(new Event("pm-access-ended"));
    $("pmContent").hidden = true;
    $("pmGate").hidden = false;
    $("pmGate").textContent = "登录已失效，请刷新页面重新登录。";
    $("pmGate").append(Object.assign(document.createElement("a"), {href:location.href, textContent:"重新进入"}));
  }
  window.addEventListener("pm-session-expired",endSession);
  async function refreshView(view, render) {
    if (!auth?.authenticated || denied.has(view)) return;
    const query = filters(view === "tasks").toString();
    const pending = loading.get(view);
    if (pending?.query === query) return;
    pending?.controller.abort();
    if (snapshots.get(view)?.query !== query) {
      clearView(view);
      errors.delete(view); showErrors();
    }
    const controller = new AbortController();
    const current = {query,controller};
    loading.set(view,current);
    const timeout = setTimeout(() => controller.abort(), 12000);
    try {
      const data = await api("/api/pipeline-monitor/" + view + "?" + query, {signal:controller.signal});
      if (loading.get(view) !== current) return;
      if ((data.timezone && data.timezone !== timezone()) ||
          (view !== "workers" && data.product != null && data.product !== ($("pmProduct")?.value || ""))) {
        throw new Error("返回的统计范围已变化，请重新刷新。");
      }
      render(data);
      snapshots.set(view,{query,at:time(Date.now())});
      errors.delete(view);
    } catch (error) {
      if (loading.get(view) !== current) return;
      if (error.status === 403) { deny(view); return; }
      const previous = snapshots.get(view);
      const reason = controller.signal.aborted ? "请求超时" : error.message;
      const label = previous ? "刷新失败，显示 " + previous.at + " 的数据" : "读取失败，点击刷新重试";
      errors.set(view, names[view] + " " + reason);
      if (view === "summary") { summaryFailed = true; renderSummarySnapshot(); }
      if (view === "workers") $("pmWorkerWindowLabel").textContent = label;
      if (view === "tasks") $("pmTaskCount").textContent = label;
    } finally {
      clearTimeout(timeout);
      if (loading.get(view) === current) {
        loading.delete(view); showErrors();
        if (query !== filters(view === "tasks").toString() && !denied.has(view)) refresh();
      }
    }
  }
  const refreshTasks = () => refreshView("tasks",renderTasks);
  function refresh() {
    return Promise.allSettled([refreshView("summary", renderSummary), refreshView("workers",renderWorkers), refreshTasks()]);
  }
  function changeFilters(event) {
    cursor = ""; history = []; nextCursor = "";
    if (["pmWindow","pmChannel","pmTimezone","pmProduct"].includes(event.target.id)) refresh();
    else refreshTasks();
  }
  async function saveCapacity(event) {
    event.preventDefault();
    const form = event.target.closest("form");
    if (!form || !capacity || capacityBusy || form.dataset.version !== String(capacity.version) || !form.reportValidity()) return;
    const fields = new FormData(form), payload = { expected_version: capacity.version };
    if (form.dataset.host) Object.assign(payload, { host_id: form.dataset.host, stage: form.dataset.stage, max_workers: event.submitter?.dataset.drain ? 0 : Number(fields.get("max_workers")) });
    else Object.assign(payload, { global_publish_limit: Number(fields.get("global_publish_limit")), channel_limits: Object.fromEntries(Object.keys(CHANNELS).map(c => [c, Number(fields.get(`channel_${c}`))])) });
    if (form.dataset.host === "cos-cloud") {
      payload.scaling_mode = fields.get("scaling_mode");
      payload.min_pending = Number(fields.get("min_pending"));
    }
    capacityBusy = true; form.querySelectorAll("button,input,select").forEach(input => input.disabled = true); notice("pmCapacityError", "");
    try {
      const path = form.dataset.host === "cos-cloud" ? "cos-capacity" : "capacity";
      const result = await api("/api/pipeline-monitor/" + path, { method: "PUT", body: JSON.stringify(payload) });
      if (result.capacity) renderCapacity(result.capacity, form);
      else delete form.dataset.edited;
    } catch (error) {
      if (error.status === 403) deny("capacity");
      else notice("pmCapacityError", error.message);
    } finally {
      capacityBusy = false;
      form.querySelectorAll("button,input,select").forEach(input => input.disabled = false);
      refresh();
    }
  }
  function clearEnrollment() { enrollmentText = ""; clearTimeout(enrollmentTimer); $("pmEnrollmentConfig").textContent = ""; $("pmEnrollmentExpiry").textContent = ""; $("pmEnrollment").hidden = true; }
  async function enroll(event) {
    event.preventDefault(); const form = event.target; if (!form.reportValidity()) return;
    const fields = new FormData(form), button = form.querySelector("button"); button.disabled = true; clearEnrollment(); notice("pmEnrollError", "");
    try {
      const result = await api("/api/pipeline-monitor/nodes/enroll", { method: "POST", body: JSON.stringify({ label: fields.get("label") }) });
      if (!auth?.authenticated || denied.has("capacity") || denied.has("workers")) return;
      enrollmentText = JSON.stringify(result, null, 2); $("pmEnrollmentConfig").textContent = enrollmentText; $("pmEnrollmentExpiry").textContent = `有效期至 ${time(result.expires_at)}（${zoneLabel()}），仅可使用一次。`; $("pmEnrollment").hidden = false;
      const expiry = Date.parse(result.expires_at); enrollmentTimer = setTimeout(clearEnrollment, Math.max(1, Math.min(900000, Number.isFinite(expiry) ? expiry - Date.now() : 900000)));
    } catch (error) { if (error.status === 403) deny("capacity"); else notice("pmEnrollError", error.message); } finally { button.disabled = false; }
  }
  async function boot() {
    $("pmShowNav").onclick = () => $("pmSidebar").classList.add("open"); $("pmHideNav").onclick = () => $("pmSidebar").classList.remove("open");
    $("pmRefresh").onclick = refresh; $("pmCapacityForms").onsubmit = saveCapacity;
    $("pmCapacityForms").oninput = event => {
      const form = event.target.closest("form");
      if (form && capacity) updateEdit(form);
    };
    $("pmEnrollOpen").onclick = () => { $("pmEnrollSection").hidden = false; };
    $("pmEnrollClose").onclick = () => { clearEnrollment(); $("pmEnrollSection").hidden = true; };
    $("pmEnrollForm").onsubmit = enroll;
    $("pmCopyEnrollment").onclick = async () => { try { if (enrollmentText) await navigator.clipboard.writeText(enrollmentText); } catch (_) { notice("pmEnrollError", "无法自动复制，请手动选中接入配置复制。"); } };
    ["pmWindow", "pmChannel", "pmTimezone", "pmProduct", "pmStage", "pmStatus", "pmHost"].forEach(id => { if ($(id)) $(id).onchange = changeFilters; });
    $("pmPrev").onclick = () => { cursor = history.pop() || ""; refreshTasks(); };
    $("pmNext").onclick = () => { if (!nextCursor) return; history.push(cursor); cursor = nextCursor; refreshTasks(); };
    try {
      auth = await api("/api/ui/topbar"); UiTopbar.render({ auth, userCard: "#userCard", authButton: "#authButton" });
      $("authButton").onclick = () => UiTopbar.handleAuthAction({ auth, api });
      const navReady = Promise.resolve(QuickNav.render({ container: "#quickNav", auth, activeKey: "pipelineMonitor" })).catch(() => notice("pmError", "导航加载失败，请刷新重试。"));
      if (!auth.authenticated) { $("pmGate").textContent = "请先登录 AI 自动后台查看制作与发布监测。"; return; }
      $("pmEnrollOpen").hidden = !auth.user?.is_admin;
      navReady.then(() => auth?.authenticated && window.AiWorkbench?.mount(auth));
      if (auth.user?.is_admin) window.dispatchEvent(new Event("pm-admin-ready"));
      $("pmGate").hidden = true; $("pmContent").hidden = false; totals({});
      const poll = () => { checkSummaryFreshness(); if (!document.hidden && !capacityBusy) refresh(); };
      timer = setInterval(poll, 15000);
      document.addEventListener("visibilitychange", () => { if (!document.hidden) { checkSummaryFreshness(); refresh(); } });
      window.addEventListener("pagehide", () => { clearInterval(timer); clearEnrollment(); });
      window.addEventListener("pageshow", event => {
        if (event.persisted && auth?.authenticated) {
          clearInterval(timer);
          timer = setInterval(poll, 15000);
          refresh();
        }
      });
      await refresh();
    } catch (error) { $("pmGate").textContent = "监测页面暂不可用，请刷新重试。"; notice("pmError", error.message); }
  }
  // Export pure render helpers for the browser contract tests without credentials.
  window.PipelineMonitor = { escape: e, number, duration, time, detailUrl, renderSummary, renderWorkers, renderTasks, renderFbSupport };
  boot();
})();
