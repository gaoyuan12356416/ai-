(function () {
  "use strict";

  const ui = window.XAutoPublish;
  const HOUR_MS = 60 * 60 * 1000;
  const DAY_MS = 24 * HOUR_MS;
  const templateId = ui.pageIdFromQuery("id");
  document.title = `${templateId ? "编辑" : "创建"} X 标签画像自动发布模板 - AI自动后台`;
  ui.setText(ui.byId("pageTitle"), `${templateId ? "编辑" : "创建"} X 标签画像自动发布模板`, "");
  const RESOURCE_TYPE_V2_OPTIONS = Object.freeze([
    { value: "0", label: "其他" },
    { value: "1", label: "翻译剧非首发" },
    { value: "2", label: "本土首发" },
    { value: "3", label: "本土对投" },
    { value: "4", label: "本土二轮采买" },
    { value: "5", label: "本土自制" },
    { value: "6", label: "翻译剧首发" },
    { value: "7", label: "首发本土动态漫" },
    { value: "8", label: "二轮本土动态漫" },
    { value: "9", label: "首发翻译动态漫" },
    { value: "10", label: "二轮翻译动态漫" },
    { value: "11", label: "翻译剧自制" },
    { value: "12", label: "漫剧自制" },
    { value: "13", label: "AI本土真人剧自制" },
    { value: "14", label: "AI本土真人剧首发" },
    { value: "15", label: "二轮本土AI真人剧" },
    { value: "16", label: "翻译AI真人剧首发" },
    { value: "17", label: "二轮翻译AI真人剧" },
    { value: "18", label: "AI本土解说剧自制" },
    { value: "19", label: "AI本土解说剧首发" },
    { value: "20", label: "AI本土解说剧二轮" },
    { value: "21", label: "AI翻译解说剧首发" },
    { value: "22", label: "AI翻译解说剧首发" },
    { value: "100", label: "小说" },
  ]);
  const RESOURCE_TYPE_V2_VALUES = new Set(RESOURCE_TYPE_V2_OPTIONS.map(item => item.value));
  const state = {
    accounts: [],
    accountMetrics: new Map(),
    authTimeNotice: "正在读取授权时间…",
    accountsLoaded: false,
    accountsLoading: false,
    accountLoadError: "",
    templateReady: false,
    selectedAccountIds: new Set(),
    selectedResourceTypes: new Set(),
    template: null,
    version: 0,
    busy: false,
    accountRefreshBusy: false,
    dirty: false,
  };

  function accountId(item) {
    return String(item && (item.id || item.account_id || item.source_account_id) || "").trim();
  }

  function accountName(item) {
    return String(item && (item.display_name || item.account_name || item.username || item.nickname) || `账号 ${accountId(item)}`);
  }

  function accountSubscription(item) {
    return String(item && (item.subscription_type || item.membership_type) || "unknown").trim().toLowerCase();
  }

  function canonicalLanguage(value) {
    const parts = String(value || "en").trim().toLowerCase().replaceAll("_", "-").split("-");
    if (parts[0] === "jp") parts[0] = "ja";
    return parts.join("-");
  }

  function accountLanguage(item) {
    return canonicalLanguage(item && item.drama_language || "en");
  }

  function accountMembershipLabel(item) {
    return ({
      basic: "X Basic",
      premium: "X Premium",
      premium_plus: "X Premium+",
      none: "无会员 · 最长 20 分钟（1200 秒）",
      unknown: "会员资格未知 · 最长 20 分钟（1200 秒）",
    })[accountSubscription(item)] || "会员资格未知 · 最长 20 分钟（1200 秒）";
  }

  function accountEligible(item) {
    if (item && item.publish_eligible !== undefined) return ui.boolValue(item.publish_eligible);
    const status = String(item && item.status || "").toLowerCase();
    return !["disabled", "disconnected", "revoke_pending"].includes(status)
      && ui.boolValue(item && item.publish_approved);
  }

  function accountApproved(item) {
    return ui.boolValue(item && item.publish_approved);
  }

  function accountRefreshable(item) {
    return accountApproved(item)
      && String(item && item.status || "").trim().toLowerCase() === "expired";
  }

  function accountEligibilityText(item) {
    const status = String(item && item.status || "").trim().toLowerCase();
    if (!accountApproved(item)) return status === "expired" ? "已到期 / 未批准发布" : "未批准发布";
    if (status === "expired") return "可尝试发布 / Token 已到期";
    if (accountEligible(item)) return "可发布";
    if (["revoked", "token_missing", "disconnected"].includes(status)) return "需重新授权";
    if (status === "scope_missing") return "授权范围不完整";
    if (status === "disabled") return "账号已停用";
    if (status === "error") return "账号校验异常";
    return "当前不可发布";
  }

  function refreshableAccounts() {
    return state.accounts.filter(accountRefreshable);
  }

  function updateAccountRefreshButton() {
    const button = ui.byId("refreshAccountEligibility");
    if (!button) return;
    const count = refreshableAccounts().length;
    button.disabled = state.accountRefreshBusy || count === 0;
    button.textContent = state.accountRefreshBusy
      ? "正在刷新账号资格…"
      : `刷新可选账号资格${count ? `（${count}）` : ""}`;
  }

  function statusText(item) {
    if (!item || !item.id) return "新模板";
    return ui.boolValue(item.enabled) || item.status === "enabled" ? "已启用" : "已停用";
  }

  function optionalNumber(value) {
    if (value == null || String(value).trim() === "") return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  }

  function accountMetric(item, metric) {
    const snapshot = state.accountMetrics.get(accountId(item));
    if (metric === "revenue") return optionalNumber(snapshot?.operating_stats?.revenue_total_usd);
    return optionalNumber(snapshot?.followers_count ?? snapshot?.public_metrics?.followers_count
      ?? item.followers_count ?? item.public_metrics?.followers_count);
  }

  function authorizationAgeMs(item, now) {
    const account = state.accountMetrics.get(accountId(item)) ?? item;
    if (account.app_authorization_status === "pending") return null;
    const first = Date.parse(account.first_authorized_at);
    return first <= now ? now - first : null;
  }

  function authorizationAgeText(age) {
    if (age === null) return "授权时长 —";
    if (age < HOUR_MS) return "已授权不足 1 小时";
    const days = Math.floor(age / DAY_MS);
    const hours = Math.floor(age % DAY_MS / HOUR_MS);
    if (!days) return `已授权 ${hours} 小时`;
    if (hours) return `已授权 ${days} 天 ${hours} 小时`;
    return age % DAY_MS ? `已授权超过 ${days} 天` : `已授权 ${days} 天`;
  }

  function metricRange(prefix) {
    return ["Min", "Max"].map(suffix => optionalNumber(ui.byId(prefix + suffix).value));
  }

  function withinRange(value, range) {
    const [min, max] = range;
    if (min === null && max === null) return true;
    return value !== null && (min === null || value >= min) && (max === null || value <= max);
  }

  async function loadAccountMetrics() {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);
    try {
      const payload = await ui.api("/api/admin/x-accounts", { signal: controller.signal });
      state.accountMetrics = new Map(ui.readItems(payload, ["items", "accounts"]).map(item => [accountId(item), item]));
      state.authTimeNotice = "";
      const meta = ui.objectValue(payload.operating_stats_meta);
      const stamp = meta.generated_at_utc ? ` · 更新于 ${ui.formatTime(meta.generated_at_utc)}` : "";
      const availability = meta.status === "stale" ? " · 收入缓存已过期，当前按上次数据筛选" : meta.status === "missing" ? " · 收入数据待刷新" : "";
      ui.setText(ui.byId("accountMetricsStatus"), `授权时长仅统计当前已授权账号，从首次授权起算，按 24 小时计一天。收入和粉丝量范围含边界${stamp}${availability}。留空不限，缺少对应数据的账号不参与该项筛选。`, "");
    } catch (_) {
      state.accountMetrics.clear();
      state.authTimeNotice = "授权时间暂不可用，请清空天数或刷新页面重试。";
      ui.setText(ui.byId("accountMetricsStatus"), "收入、粉丝量和授权时间暂不可用，仍可手动选择账号。请刷新页面重试。", "");
    } finally {
      clearTimeout(timeout);
      renderAccounts();
    }
  }

  function selectedListedIds() {
    const ids = Array.from(state.selectedAccountIds);
    if (!state.accountsLoaded) return ids;
    const listed = new Set(state.accounts.map(accountId));
    return ids.filter(id => listed.has(id));
  }

  function renderAccounts() {
    const list = ui.byId("accountList");
    ui.clear(list);
    if (!state.accountsLoaded) {
      list.appendChild(ui.element("div", { className: "empty", text: state.accountLoadError || "正在加载账号…" }));
      if (state.accountLoadError) {
        const retry = ui.element("button", { className: "button small", text: "重新加载账号", type: "button" });
        retry.addEventListener("click", () => void loadAccountOptions());
        list.appendChild(retry);
      }
      ui.setText(ui.byId("accountResultCount"), `共已选 ${state.selectedAccountIds.size} 个账号，账号列表${state.accountLoadError ? "暂不可用" : "正在加载"}。`, "");
      updateSummary();
      return;
    }
    const query = ui.byId("accountSearch").value.trim().toLowerCase();
    const membershipFilter = ui.byId("accountMembershipFilter").value;
    const revenueRange = metricRange("accountRevenue");
    const followersRange = metricRange("accountFollowers");
    const daysInput = ui.byId("accountAuthDays");
    const authDays = optionalNumber(daysInput.value);
    const now = Date.now();
    const invalidRange = [revenueRange, followersRange].some(([min, max]) => min !== null && max !== null && min > max);
    const filterNotice = !daysInput.validity.valid ? "授权天数请输入 0 或正整数。"
      : invalidRange ? "最低值不能大于最高值，请调整筛选范围。"
      : authDays !== null ? state.authTimeNotice : "";
    const visible = state.accounts.filter(item => {
      if (filterNotice || !withinRange(accountMetric(item, "revenue"), revenueRange)
        || !withinRange(accountMetric(item, "followers"), followersRange)) return false;
      if (authDays !== null) {
        const age = authorizationAgeMs(item, now);
        if (age === null || age <= authDays * DAY_MS) return false;
      }
      const subscription = accountSubscription(item);
      const membership = ["basic", "premium", "premium_plus"].includes(subscription)
        ? "member" : (subscription === "none" ? "non_member" : "unknown");
      if (membershipFilter !== "all" && membership !== membershipFilter) return false;
      if (!query) return true;
      return `${accountId(item)} ${item && item.x_user_id || ""} ${item && item.username ? "@" + item.username : ""} ${accountName(item)} ${accountSubscription(item)} ${accountLanguage(item)} ${item && item.status || ""}`.toLowerCase().includes(query);
    });
    const [sortMetric, sortDirection] = ui.byId("accountMetricSort").value.split("_");
    if (["revenue", "followers"].includes(sortMetric)) visible.sort((a, b) => {
      const left = accountMetric(a, sortMetric), right = accountMetric(b, sortMetric);
      if (left === null) return right === null ? 0 : 1;
      if (right === null) return -1;
      return (left - right) * (sortDirection === "asc" ? 1 : -1);
    });
    const visibleSelected = visible.filter(item => state.selectedAccountIds.has(accountId(item))).length;
    ui.setText(ui.byId("accountResultCount"), filterNotice ||
      `显示 ${visible.length} / ${state.accounts.length} 个账号，当前结果已选 ${visibleSelected} 个；共已选 ${selectedListedIds().length} 个（含筛选外账号）。`, "");
    if (!visible.length) {
      list.appendChild(ui.element("div", { className: "empty", text: filterNotice ? "已选账号会保留。" : "没有匹配的账号。" }));
      updateSummary();
      updateAccountRefreshButton();
      return;
    }
    visible.forEach(item => {
      const id = accountId(item);
      if (!id) return;
      const label = ui.element("label", { className: "account-option" });
      const eligible = accountEligible(item);
      const checkbox = ui.element("input", {
        type: "checkbox",
        attributes: { "aria-label": `选择 ${accountName(item)}` },
        dataset: {
          accountId: id,
          accountEligible: eligible ? "1" : "0",
        },
      });
      checkbox.checked = state.selectedAccountIds.has(id);
      checkbox.disabled = false;
      const details = ui.element("div");
      details.appendChild(ui.element("strong", { text: accountName(item) }));
      details.appendChild(ui.element("span", { className: "secondary mono", text: id }));
      const metrics = ui.element("div", { className: "account-metric-values" });
      const revenue = accountMetric(item, "revenue"), followers = accountMetric(item, "followers");
      metrics.appendChild(ui.element("span", { text: `累计收入 ${revenue === null ? "—" : "$" + revenue.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` }));
      metrics.appendChild(ui.element("span", { text: `粉丝 ${followers === null ? "—" : followers.toLocaleString("zh-CN")}` }));
      metrics.appendChild(ui.element("span", { text: authorizationAgeText(authorizationAgeMs(item, now)) }));
      details.appendChild(metrics);
      const meta = ui.element("div");
      meta.appendChild(ui.element("span", {
        className: `language-chip${eligible ? "" : " badge warning"}`,
        text: eligible ? accountEligibilityText(item) : `${accountEligibilityText(item)} · 发布时自动跳过`,
      }));
      meta.appendChild(ui.element("span", { className: "secondary", text: accountMembershipLabel(item) }));
      meta.appendChild(ui.element("span", {
        className: "language-chip",
        text: `剧语言 ${accountLanguage(item)}`,
      }));
      label.append(checkbox, details, meta);
      list.appendChild(label);
    });
    updateSummary();
    updateAccountRefreshButton();
  }

  function selectedScheduleMode() {
    return ui.byId("scheduleModeRandom").checked ? "random" : "fixed";
  }

  function timeValues() {
    return Array.from(ui.byId("publishTimes").querySelectorAll("input[data-publish-time]"))
      .map(input => input.value.trim())
      .filter(Boolean);
  }

  function addTimeRow(value) {
    const container = ui.byId("publishTimes");
    const row = ui.element("div", { className: "time-row" });
    const input = ui.element("input", {
      type: "time",
      attributes: { step: "60", "data-publish-time": "1", "aria-label": "固定发布时间" },
    });
    input.value = /^\d{2}:\d{2}$/.test(String(value || "")) ? String(value) : "11:00";
    const remove = ui.element("button", { className: "button small", text: "删除", type: "button", dataset: { removeTime: "1" } });
    row.append(input, remove);
    container.appendChild(row);
    syncTimeRemoveButtons();
  }

  function syncTimeRemoveButtons() {
    const buttons = ui.byId("publishTimes").querySelectorAll("button[data-remove-time]");
    buttons.forEach(button => { button.disabled = buttons.length <= 1; });
  }

  function setTimeRows(values) {
    ui.clear(ui.byId("publishTimes"));
    const times = Array.isArray(values) && values.length ? values : ["11:00"];
    times.forEach(addTimeRow);
  }

  function setValue(id, value, fallback) {
    const node = ui.byId(id);
    if (!node) return;
    node.value = value == null || value === "" ? (fallback == null ? "" : fallback) : String(value);
  }

  function resourceTypeText(item) {
    return `${item.label}（${item.value}）`;
  }

  function setResourceTypeMenuOpen(open) {
    ui.byId("dramaResourceTypeMenu").classList.toggle("hidden", !open);
    ui.byId("dramaResourceTypes").setAttribute("aria-expanded", open ? "true" : "false");
  }

  function updateResourceTypeLabel() {
    const selected = RESOURCE_TYPE_V2_OPTIONS.filter(item => state.selectedResourceTypes.has(item.value));
    let text = "不限类型";
    if (selected.length === 1) text = resourceTypeText(selected[0]);
    else if (selected.length === 2) text = selected.map(resourceTypeText).join("、");
    else if (selected.length > 2) text = `已选择 ${selected.length} 种类型`;
    ui.setText(ui.byId("dramaResourceTypeLabel"), text, "不限类型");
  }

  function renderResourceTypes() {
    const options = ui.byId("dramaResourceTypeOptions");
    ui.clear(options);
    RESOURCE_TYPE_V2_OPTIONS.forEach(item => {
      const label = ui.element("label", { className: "multi-select-option" });
      const checkbox = ui.element("input", {
        type: "checkbox",
        attributes: { "aria-label": resourceTypeText(item) },
        dataset: { resourceType: item.value },
      });
      checkbox.checked = state.selectedResourceTypes.has(item.value);
      label.append(checkbox, ui.element("span", { text: resourceTypeText(item) }));
      options.appendChild(label);
    });
    updateResourceTypeLabel();
  }

  function setResourceTypes(values) {
    const normalized = Array.isArray(values)
      ? values.map(value => String(value).trim()).filter(value => RESOURCE_TYPE_V2_VALUES.has(value))
      : [];
    state.selectedResourceTypes = new Set(normalized);
    renderResourceTypes();
  }

  function ruleValue(rule, key) {
    const value = ui.objectValue(rule)[key];
    return value == null ? "" : value;
  }

  function hydrateTemplate(item) {
    state.template = ui.objectValue(item);
    const config = ui.objectValue(state.template.config);
    window.MaterialProductPicker.render(config);
    const configValue = (key, fallback) => state.template[key] !== undefined ? state.template[key] : config[key] !== undefined ? config[key] : fallback;
    state.version = Math.max(0, ui.numberValue(state.template.version || state.template.current_version, 0));
    setValue("templateName", state.template.name);
    setValue("platform", configValue("platform", 0), "0");
    setValue("profileModel", "revenue", "revenue");
    setValue("metricWindowDays", configValue("metric_window_days", 7), "7");
    setValue("bodyTemplate", configValue("body_template", ""));
    document.getElementById("randomTemplateEnabled").checked = configValue("random_template_enabled", false) === true;
    setValue("dramaLaunchWindowDays", configValue("drama_launch_window_days", 0), "0");
    setValue("cooldownDays", configValue("cooldown_days", 0), "0");
    setValue("materialWindowDays", configValue("material_window_days", 30), "30");
    setValue("batchMaterialAccountLimit", configValue("batch_material_account_limit", 1), "1");

    const drama = ui.objectValue(configValue("drama_rule", {}));
    const material = ui.objectValue(configValue("material_rule", {}));
    const upload = material.upload_time;
    setValue("uploadMode", upload?.recent_days ? "recent" : upload?.start || upload?.end ? "range" : "all");
    setValue("uploadDays", upload?.recent_days, "7");
    setValue("uploadStartDate", upload?.start?.slice(0, 10));
    setValue("uploadStartTime", upload?.start?.slice(11), "00:00");
    setValue("uploadEndDate", upload?.end?.slice(0, 10));
    setValue("uploadEndTime", upload?.end?.slice(11), "23:59");
    window.XEffectFields.fill("drama", drama);
    window.XEffectFields.fill("material", material);
    const resourceTypes = Array.isArray(drama.resource_type_v2) ? drama.resource_type_v2 : [];
    setResourceTypes(resourceTypes);
    setValue("dramaRoasMin", ruleValue(drama, "roas_min"));
    setValue("dramaRoasMax", ruleValue(drama, "roas_max"));
    setValue("dramaSpendMin", ruleValue(drama, "spend_min"));
    setValue("dramaSpendMax", ruleValue(drama, "spend_max"));
    setValue("dramaSortBy", drama.sort_by, "roas");
    setValue("dramaSortDirection", drama.sort_direction, "desc");
    setValue("materialDurationMin", ruleValue(material, "duration_min_seconds"));
    setValue("materialDurationMax", ruleValue(material, "duration_max_seconds"));
    setValue("materialRoasMin", ruleValue(material, "roas_min"));
    setValue("materialRoasMax", ruleValue(material, "roas_max"));
    setValue("materialSpendMin", ruleValue(material, "spend_min"));
    setValue("materialSpendMax", ruleValue(material, "spend_max"));
    setValue("materialSortBy", material.sort_by, "roas");
    setValue("materialSortDirection", material.sort_direction, "desc");

    const rawAccountIds = configValue("account_ids", []);
    const accountIds = Array.isArray(rawAccountIds) ? rawAccountIds : [];
    state.selectedAccountIds = new Set(accountIds.map(String));
    const schedule = ui.objectValue(configValue("schedule", {}));
    const randomMode = schedule.mode === "random";
    ui.byId("scheduleModeRandom").checked = randomMode;
    ui.byId("scheduleModeFixed").checked = !randomMode;
    setTimeRows(schedule.times);
    setValue("randomDailyCount", schedule.daily_count || schedule.random_daily_count, "1");
    setValue("randomStart", schedule.start, "00:00");
    setValue("randomEnd", schedule.end, "23:59");
    renderScheduleMode();

    ui.setText(ui.byId("pageTitle"), `编辑 X 标签画像自动发布模板 · ${state.template.name || templateId}`, "");
    const badge = ui.byId("templateStatusBadge");
    ui.setText(badge, statusText(state.template), "");
    badge.className = `badge ${ui.boolValue(state.template.enabled) || state.template.status === "enabled" ? "success" : "warning"}`;
    renderAccounts();
    updateSummary();
    state.dirty = false;
  }

  function renderScheduleMode() {
    const random = selectedScheduleMode() === "random";
    ui.byId("fixedScheduleFields").classList.toggle("hidden", random);
    ui.byId("randomScheduleFields").classList.toggle("hidden", !random);
    updateSummary();
  }

  function sortSummary(prefix) {
    const metric = ui.byId(`${prefix}SortBy`).value === "spend" ? "消耗" : "D0 ROAS";
    const direction = ui.byId(`${prefix}SortDirection`).value === "asc" ? "正序" : "倒序";
    return `${metric} / ${direction}`;
  }

  function readUploadTime() {
    const mode = ui.byId("uploadMode").value;
    if (mode === "all") return null;
    if (mode === "recent") {
      const days = integerValue("uploadDays");
      if (!Number.isInteger(days) || days < 1 || days > 3650) throw new Error("最近上传天数须为 1 至 3650 的整数。");
      return { recent_days: days };
    }
    const range = {};
    for (const key of ["Start", "End"]) {
      const date = ui.byId("upload" + key + "Date");
      const time = ui.byId("upload" + key + "Time");
      if (date.validity.badInput || time.validity.badInput) throw new Error("请填写完整的素材上传日期和时间。");
      if (date.value) range[key.toLowerCase()] = date.value + "T" + (time.value || (key === "Start" ? "00:00" : "23:59"));
    }
    if (!range.start && !range.end) throw new Error("请选择上传开始或结束日期。");
    if (range.start && range.end && range.start > range.end) throw new Error("素材上传开始时间不能晚于结束时间。");
    return range;
  }

  function updateUploadSummary() {
    const mode = ui.byId("uploadMode").value;
    ui.byId("uploadRecent").classList.toggle("hidden", mode !== "recent");
    ui.byId("uploadRange").classList.toggle("hidden", mode !== "range");
    ui.setText(ui.byId("uploadHint"), {
      all: "按素材首次上传到素材库的时间筛选，适用于所有已选产品。",
      recent: "每次选材时向前计算，每天按 24 小时计。",
      range: "可只选开始或结束日期。默认包含所选日期全天，结束时间包含该分钟。",
    }[mode]);
    let summary = "不限";
    try {
      const upload = readUploadTime();
      if (upload?.recent_days) summary = `最近 ${upload.recent_days} 天`;
      else if (upload) {
        const from = upload.start?.replace("T", " ");
        const to = upload.end?.replace("T", " ");
        summary = from && to ? `${from} 至 ${to}` : from ? `从 ${from} 起` : `截至 ${to}`;
      }
    } catch (error) {
      summary = error.message;
    }
    ui.setText(ui.byId("summaryUpload"), summary);
  }

  function updateSummary() {
    updateUploadSummary();
    ui.setText(ui.byId("summaryProfileModel"), ui.byId("profileModel").selectedOptions[0]?.textContent || "收入画像");
    const count = selectedListedIds().length;
    const removed = state.selectedAccountIds.size - count;
    ui.setText(ui.byId("selectedAccountCount"), `已选 ${count} 个`, "");
    ui.setText(ui.byId("summaryVersion"), state.version ? `v${state.version}` : "新模板", "");
    const languages = Array.from(new Set(state.accounts
      .filter(item => state.selectedAccountIds.has(accountId(item)))
      .map(accountLanguage))).sort();
    ui.setText(ui.byId("summaryLanguage"), !state.accountsLoaded ? "正在读取所选账号语言" : languages.length
      ? `账户设置：${languages.join("、")}` : "读取 X 账户设置", "");
    ui.setText(ui.byId("summaryAccounts"), removed
      ? `${count} 个（另有 ${removed} 个账号已移除，保存时将从模板清理）` : `${count} 个`, "");
    ui.setText(ui.byId("summaryMetric"), `platform=${ui.byId("platform").value || "0"} / ${ui.byId("metricWindowDays").value || "7"} 天`, "");
    ui.setText(ui.byId("summaryDramaSort"), sortSummary("drama"), "");
    ui.setText(ui.byId("summaryMaterialSort"), sortSummary("material"), "");
    if (selectedScheduleMode() === "random") {
      ui.setText(ui.byId("summarySchedule"), `每天随机 ${ui.byId("randomDailyCount").value || "1"} 次`, "");
    } else {
      const times = timeValues();
      ui.setText(ui.byId("summarySchedule"), times.length ? `每天 ${times.join("、")}` : "未设置", "");
    }
    const bodyTemplate = ui.byId("bodyTemplate").value;
    ui.setText(ui.byId("bodyTemplateCount"), `${bodyTemplate.length} / 2000`, "");
  }

  function parseResourceTypes() {
    return RESOURCE_TYPE_V2_OPTIONS
      .filter(item => state.selectedResourceTypes.has(item.value))
      .map(item => item.value);
  }

  function decimalOrNull(id) {
    const raw = ui.byId(id).value.trim();
    return raw === "" ? null : raw;
  }

  function integerValue(id, fallback) {
    const raw = ui.byId(id).value.trim();
    if (raw === "" && fallback !== undefined) return fallback;
    return Number(raw);
  }

  function validateRange(minId, maxId, label) {
    const min = decimalOrNull(minId);
    const max = decimalOrNull(maxId);
    if (min != null && Number(min) < 0 || max != null && Number(max) < 0) throw new Error(`${label}不能小于 0。`);
    if (min != null && max != null && Number(min) > Number(max)) throw new Error(`${label}最小值不能大于最大值。`);
  }

  function buildPayload() {
    const name = ui.byId("templateName").value.trim();
    if (!name) throw new Error("请填写模板名称。");
    const accountIds = selectedListedIds();
    if (!accountIds.length) throw new Error("请至少选择一个现有 X 账号。");
    const bodyTemplate = ui.byId("bodyTemplate").value.replace(/\r\n?/g, "\n").trim();
    if (!bodyTemplate) throw new Error("请填写 X Post 正文模板。");
    if (bodyTemplate.length > 2000) throw new Error("X Post 正文模板不能超过 2000 个字符。");
    const macros = Array.from(bodyTemplate.matchAll(/\{\{([a-z_]+)\}\}/g), match => match[1]);
    const unmatched = bodyTemplate.replace(/\{\{([a-z_]+)\}\}/g, "");
    if (unmatched.includes("{{") || unmatched.includes("}}")) throw new Error("X Post 正文模板包含不完整或格式无效的宏。");
    const allowedMacros = new Set(["drama_name", "desc", "url"]);
    const unknownMacros = Array.from(new Set(macros.filter(macro => !allowedMacros.has(macro))));
    if (unknownMacros.length) throw new Error(`X Post 正文模板包含不支持的宏：${unknownMacros.join("、")}。`);
    for (const requiredMacro of ["drama_name", "desc"]) {
      if (macros.filter(macro => macro === requiredMacro).length !== 1) throw new Error(`X Post 正文模板必须且只能包含一次 {{${requiredMacro}}}。`);
    }
    if (macros.filter(macro => macro === "url").length > 1) throw new Error("X Post 正文模板中的 {{url}} 最多出现一次。");
    const metricWindowDays = integerValue("metricWindowDays", 7);
    if (!Number.isInteger(metricWindowDays) || metricWindowDays < 1 || metricWindowDays > 30) throw new Error("指标统计窗口必须为 1–30 天。");
    const launchWindow = window.normalizeDramaLaunchWindow(ui.byId("dramaLaunchWindowDays").value);
    const cooldown = integerValue("cooldownDays", 0);
    const materialWindowDays = integerValue("materialWindowDays", 30);
    const batchMaterialAccountLimit = integerValue("batchMaterialAccountLimit");
    if (!Number.isSafeInteger(batchMaterialAccountLimit) || batchMaterialAccountLimit < 1) {
      throw new Error("同批同素材账号上限必须为正整数。");
    }
    if (!Number.isInteger(materialWindowDays) || materialWindowDays < 1 || materialWindowDays > 3650) throw new Error("素材窗口期必须为 1–3650 天的整数。");
    if (!Number.isInteger(cooldown) || cooldown < 0) throw new Error("同剧冷却窗口必须为大于等于 0 的整数。");

    validateRange("dramaRoasMin", "dramaRoasMax", "剧 D0 ROAS");
    validateRange("dramaSpendMin", "dramaSpendMax", "剧消耗");
    validateRange("materialRoasMin", "materialRoasMax", "素材 D0 ROAS");
    validateRange("materialSpendMin", "materialSpendMax", "素材消耗");
    validateRange("materialDurationMin", "materialDurationMax", "素材时长");
    const durationMin = integerValue("materialDurationMin", null);
    const durationMax = integerValue("materialDurationMax", null);
    if (durationMin != null && (!Number.isSafeInteger(durationMin) || durationMin < 0)) throw new Error("素材最小时长必须为非负整数，或留空不限。");
    if (durationMax != null && (!Number.isSafeInteger(durationMax) || durationMax < 1)) throw new Error("素材最长时长必须为正整数，或留空不限。");
    if (durationMin != null && durationMax != null && durationMin > durationMax) throw new Error("素材时长最小值不能大于最大值。");

    const mode = selectedScheduleMode();
    let schedule;
    if (mode === "random") {
      const dailyCount = integerValue("randomDailyCount");
      if (!Number.isInteger(dailyCount) || dailyCount < 1 || dailyCount > 24) throw new Error("每天随机发布次数必须为 1–24。");
      const start = ui.byId("randomStart").value;
      const end = ui.byId("randomEnd").value;
      if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(start) || !/^([01]\d|2[0-3]):[0-5]\d$/.test(end) || start >= end) throw new Error("请设置有效的随机发布时间范围。");
      const lower = Number(start.slice(0, 2)) * 60 + Number(start.slice(3));
      const upper = Number(end.slice(0, 2)) * 60 + Number(end.slice(3));
      if (lower + (lower % 60 === 0 ? 1 : 0) + (dailyCount - 1) * 60 > upper) throw new Error("时间范围不足：每个频道两次发布至少间隔60分钟，并避开整点。");
      schedule = { mode: "random", daily_count: dailyCount, start, end };
    } else {
      const times = Array.from(new Set(timeValues())).sort();
      if (!times.length) throw new Error("请至少设置一个固定发布时间。");
      if (times.some(value => !/^([01]\d|2[0-3]):[0-5]\d$/.test(value))) throw new Error("固定发布时间格式无效。");
      schedule = { mode: "fixed", times };
    }

    const payload = {
      name,
      account_ids: accountIds,
      material_products: window.MaterialProductPicker.read(),
      body_template: bodyTemplate,
      profile_model: ui.byId("profileModel").value,
      random_template_enabled: document.getElementById("randomTemplateEnabled").checked,
      metric_window_days: metricWindowDays,
      drama_launch_window_days: launchWindow,
      cooldown_days: cooldown,
      material_window_days: materialWindowDays,
      batch_material_account_limit: batchMaterialAccountLimit,
      platform: integerValue("platform", 0),
      drama_rule: {
        resource_type_v2: parseResourceTypes(),
        spend_min: decimalOrNull("dramaSpendMin"),
        spend_max: decimalOrNull("dramaSpendMax"),
        roas_min: decimalOrNull("dramaRoasMin"),
        roas_max: decimalOrNull("dramaRoasMax"),
        sort_by: ui.byId("dramaSortBy").value,
        sort_direction: ui.byId("dramaSortDirection").value,
      },
      material_rule: {
        upload_time: readUploadTime(),
        duration_min_seconds: durationMin,
        duration_max_seconds: durationMax,
        spend_min: decimalOrNull("materialSpendMin"),
        spend_max: decimalOrNull("materialSpendMax"),
        roas_min: decimalOrNull("materialRoasMin"),
        roas_max: decimalOrNull("materialRoasMax"),
        sort_by: ui.byId("materialSortBy").value,
        sort_direction: ui.byId("materialSortDirection").value,
      },
      schedule,
    };
    Object.assign(payload.drama_rule, window.XEffectFields.read("drama"));
    Object.assign(payload.material_rule, window.XEffectFields.read("material"));
    if (templateId) payload.expected_version = state.version;
    return payload;
  }

  async function loadAccounts() {
    const payload = await ui.api(`${ui.API_BASE}/accounts`);
    state.accounts = ui.readItems(payload, ["accounts", "items"]);
    state.accountsLoaded = true;
  }

  async function loadAccountOptions() {
    if (state.accountsLoading) return;
    state.accountsLoading = true;
    state.accountLoadError = "";
    renderAccounts();
    try {
      await loadAccounts();
    } catch (error) {
      state.accountLoadError = error.message || "账号读取失败，已保存的选择仍保留。";
    } finally {
      state.accountsLoading = false;
      renderAccounts();
      ui.byId("saveTemplate").disabled = !state.templateReady || !state.accountsLoaded || state.busy;
    }
  }

  async function refreshAccountEligibility() {
    if (state.accountRefreshBusy || state.busy) return;
    const candidates = refreshableAccounts();
    if (!candidates.length) {
      ui.showToast("没有已批准且需要刷新的账号。", false);
      return;
    }
    state.accountRefreshBusy = true;
    ui.byId("saveTemplate").disabled = true;
    updateAccountRefreshButton();
    let refreshed = 0;
    const failures = [];
    try {
      for (let index = 0; index < candidates.length; index += 1) {
        const candidate = candidates[index];
        const id = accountId(candidate);
        ui.setText(
          ui.byId("accountRefreshStatus"),
          `正在刷新 ${accountName(candidate)}（${index + 1}/${candidates.length}）…`,
          "",
        );
        try {
          const payload = await ui.api(`${ui.API_BASE}/accounts/${encodeURIComponent(id)}/verify`, {
            method: "POST",
            body: "{}",
          });
          const account = ui.readItem(payload, ["account", "item"]);
          const position = state.accounts.findIndex(item => accountId(item) === id);
          if (position >= 0 && accountId(account) === id) state.accounts[position] = account;
          if (accountEligible(account)) refreshed += 1;
          else failures.push(`${accountName(candidate)}：刷新后仍不可发布`);
        } catch (error) {
          failures.push(`${accountName(candidate)}：${error.message || "刷新失败"}`);
          if (error.status === 429 || error.code === "x_post_rate_limited") break;
        } finally {
          renderAccounts();
        }
      }
      try {
        await loadAccounts();
      } catch (_) {
        // Keep the verified response already returned by the write request.
      }
      renderAccounts();
      const message = failures.length
        ? `已恢复 ${refreshed} 个可选账号，${failures.length} 个未恢复。${failures[0]}`
        : `已恢复 ${refreshed} 个可选账号。`;
      ui.setText(ui.byId("accountRefreshStatus"), message, "");
      ui.byId("accountRefreshStatus").className = failures.length ? "helper warning-text" : "helper success-text";
      ui.showToast(message, failures.length > 0);
    } finally {
      state.accountRefreshBusy = false;
      ui.byId("saveTemplate").disabled = false;
      updateAccountRefreshButton();
    }
  }

  async function loadTemplate() {
    if (!templateId) return null;
    const payload = await ui.api(`${ui.API_BASE}/templates/${templateId}`);
    return ui.readItem(payload, ["template", "item"]);
  }

  async function saveTemplate(event) {
    event.preventDefault();
    if (!state.templateReady || !state.accountsLoaded || state.busy || state.accountRefreshBusy) return;
    let payload;
    try {
      payload = buildPayload();
    } catch (error) {
      ui.setText(ui.byId("formStatus"), error.message, "");
      ui.byId("formStatus").className = "status-line error";
      ui.showToast(error.message, true);
      return;
    }
    state.busy = true;
    ui.byId("saveTemplate").disabled = true;
    ui.setText(ui.byId("formStatus"), "正在保存模板…", "");
    ui.byId("formStatus").className = "status-line";
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 30000);
    try {
      const path = templateId ? `${ui.API_BASE}/templates/${templateId}` : `${ui.API_BASE}/templates`;
      await ui.api(path, { method: "POST", body: JSON.stringify(payload), signal: controller.signal });
      state.dirty = false;
      ui.setText(ui.byId("formStatus"), "模板已保存。", "");
      ui.byId("formStatus").className = "status-line success";
      ui.showToast("模板已保存；新模板默认保持关闭。", false);
      location.href = "/x-tag-auto-publish-templates.html";
    } catch (error) {
      const message = controller.signal.aborted
        ? "保存请求超时，结果尚未确认。请先到模板列表核对，确认未保存后再重试；当前填写内容已保留。"
        : (error.message || "模板保存失败。");
      ui.setText(ui.byId("formStatus"), message, "");
      ui.byId("formStatus").className = "status-line error";
      ui.showToast(message, true);
    } finally {
      clearTimeout(timeout);
      state.busy = false;
      ui.byId("saveTemplate").disabled = false;
    }
  }

  function bindEvents() {
    ui.byId("templateForm").addEventListener("submit", event => void saveTemplate(event));
    ui.byId("dramaResourceTypes").addEventListener("click", () => {
      const expanded = ui.byId("dramaResourceTypes").getAttribute("aria-expanded") === "true";
      setResourceTypeMenuOpen(!expanded);
    });
    ui.byId("dramaResourceTypeOptions").addEventListener("change", event => {
      const checkbox = event.target.closest("input[data-resource-type]");
      if (!checkbox) return;
      if (checkbox.checked) state.selectedResourceTypes.add(checkbox.dataset.resourceType);
      else state.selectedResourceTypes.delete(checkbox.dataset.resourceType);
      state.dirty = true;
      updateResourceTypeLabel();
    });
    ui.byId("clearDramaResourceTypes").addEventListener("click", () => {
      state.selectedResourceTypes.clear();
      ui.byId("dramaResourceTypeOptions").querySelectorAll("input[data-resource-type]").forEach(checkbox => {
        checkbox.checked = false;
      });
      state.dirty = true;
      updateResourceTypeLabel();
    });
    document.addEventListener("click", event => {
      if (!event.target.closest("#dramaResourceTypePicker")) setResourceTypeMenuOpen(false);
    });
    document.addEventListener("keydown", event => {
      if (event.key === "Escape") setResourceTypeMenuOpen(false);
    });
    ui.byId("accountMembershipFilter").addEventListener("change", renderAccounts);
    const accountFilterInputs = ["accountSearch", "accountRevenueMin", "accountRevenueMax", "accountFollowersMin", "accountFollowersMax", "accountAuthDays"];
    accountFilterInputs.forEach(id => {
      ui.byId(id).addEventListener("input", renderAccounts);
    });
    ui.byId("accountAuthDays").addEventListener("keydown", event => {
      if (event.key === "Enter") event.preventDefault();
    });
    ui.byId("accountMetricSort").addEventListener("change", renderAccounts);
    ui.byId("resetAccountFilters").addEventListener("click", () => {
      accountFilterInputs.forEach(id => { ui.byId(id).value = ""; });
      ui.byId("accountMembershipFilter").value = "all";
      ui.byId("accountMetricSort").value = "default";
      renderAccounts();
    });
    ui.byId("refreshAccountEligibility").addEventListener("click", () => void refreshAccountEligibility());
    ui.byId("accountList").addEventListener("change", event => {
      const checkbox = event.target.closest("input[data-account-id]");
      if (!checkbox) return;
      if (checkbox.checked) state.selectedAccountIds.add(checkbox.dataset.accountId);
      else state.selectedAccountIds.delete(checkbox.dataset.accountId);
      state.dirty = true;
      renderAccounts();
    });
    ui.byId("selectVisibleAccounts").addEventListener("click", () => {
      ui.byId("accountList").querySelectorAll("input[data-account-id]").forEach(checkbox => {
        checkbox.checked = true;
        state.selectedAccountIds.add(checkbox.dataset.accountId);
      });
      state.dirty = true;
      renderAccounts();
    });
    ui.byId("clearAccounts").addEventListener("click", () => {
      state.selectedAccountIds.clear();
      state.dirty = true;
      renderAccounts();
    });
    ui.byId("addPublishTime").addEventListener("click", () => {
      addTimeRow("11:00");
      state.dirty = true;
      updateSummary();
    });
    ui.byId("publishTimes").addEventListener("click", event => {
      const button = event.target.closest("button[data-remove-time]");
      if (!button || button.disabled) return;
      button.closest(".time-row")?.remove();
      syncTimeRemoveButtons();
      state.dirty = true;
      updateSummary();
    });
    ui.byId("scheduleModeFixed").addEventListener("change", renderScheduleMode);
    ui.byId("scheduleModeRandom").addEventListener("change", renderScheduleMode);
    ui.byId("templateForm").addEventListener("input", event => {
      if (event.target.closest(".account-metric-filters") || event.target.matches("#accountSearch, #accountMembershipFilter")) return;
      state.dirty = true;
      updateSummary();
    });
    ui.byId("templateForm").addEventListener("change", event => {
      if (event.target.closest(".account-metric-filters") || event.target.matches("#accountSearch, #accountMembershipFilter")) return;
      state.dirty = true;
      updateSummary();
    });
    window.addEventListener("beforeunload", event => {
      if (!state.dirty || state.busy || state.accountRefreshBusy) return;
      event.preventDefault();
      event.returnValue = "";
    });
  }

  void ui.initShell({
    activeKey: "xAutoPublishTemplates",
    onReady: async () => {
      window.MaterialProductPicker.render();
      bindEvents();
      setTimeRows(["11:00"]);
      setResourceTypes([]);
      ui.byId("retryEditorLoad").addEventListener("click", () => location.reload());
      // Fetch the small configuration immediately; account options are independent.
      const templateRequest = loadTemplate();
      const accountRequest = loadAccountOptions();
      try {
        const templateResult = await templateRequest;
        if (templateId) {
          if (!templateResult || !templateResult.id && !templateResult.template_id) throw new Error("模板不存在或不可访问。");
          hydrateTemplate(templateResult);
        } else {
          renderAccounts();
          renderScheduleMode();
          updateSummary();
          state.dirty = false;
        }
        state.templateReady = true;
        ui.hide(ui.byId("editorLoading"));
        ui.show(ui.byId("editorContent"));
        ui.byId("saveTemplate").disabled = !state.accountsLoaded;
        // Show the editor first; finish account options before fetching the larger
        // optional metrics snapshot so both lists do not compete for bandwidth.
        await accountRequest;
        void loadAccountMetrics();
      } catch (error) {
        ui.setText(ui.byId("editorLoadingMessage"), error.message || "模板配置读取失败，请重试。", "");
        ui.show(ui.byId("retryEditorLoad"));
        ui.setText(ui.byId("formStatus"), error.message || "页面数据加载失败。", "");
        ui.byId("formStatus").className = "status-line error";
        ui.byId("saveTemplate").disabled = true;
        ui.showToast(error.message || "页面数据加载失败", true);
      }
    },
  });
})();
