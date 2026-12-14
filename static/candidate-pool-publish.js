/* One submitted candidate pool, one durable template run, for FB and X. */
(() => {
  "use strict";
  const el = (tag, text, cls) => { const node = document.createElement(tag); if (text) node.textContent = text; if (cls) node.className = cls; return node; };
  async function json(url, options = {}) {
    const response = await fetch(url, {credentials: "same-origin", cache: "no-store", ...options});
    const result = await response.json();
    if (!response.ok) { const error = Error(result.message || result.error_message || "请求未完成"); error.code = result.code || result.error; throw error; }
    return result;
  }
  async function open(platform, templateId, kind = "drama") {
    if (document.getElementById("candidatePoolDialog")) return;
    const isX = platform === "x", isDrama = kind === "drama";
    const base = isX ? "/api/admin/x-tag-auto-publish" : "/api/admin/fb-auto-publish";
    const records = isX ? "/x-tag-auto-publish-runs.html" : "/fb-auto-publish-runs.html";
    const label = isDrama ? "爆款剧发布" : "爆款素材发布";
    const dialog = el("dialog"); dialog.id = "candidatePoolDialog";
    dialog.style.width = "min(680px, calc(100vw - 32px))";
    dialog.setAttribute("aria-labelledby", "candidatePoolTitle");
    const head = el("div", "", "dialog-head"), title = el("h2", label); title.id = "candidatePoolTitle"; head.append(title);
    const body = el("div", "", "dialog-body"); body.style.display = "grid"; body.style.gap = "12px";
    body.append(el("p", "本次所有 ID 合为一个候选池，只执行一轮模板。每个频道最多选择一条素材；同一素材可被多个符合条件的频道选用。"));
    body.append(el("p", "语言、画像、来源、上线时间、指标、冷却、制作和文案均按模板执行。没有合格候选内容的频道会跳过，本次不修改日常排期。"));
    const type = el("select"); type.id = "candidatePoolType";
    for (const [value, text] of [["content_id", "剧 ID（单语言版本）"], ["resource_id", "资源 ID（关联各语言版本）"]]) {
      const option = el("option", text); option.value = value; type.append(option);
    }
    if (isDrama) { const l = el("label", "ID 类型"); l.htmlFor = type.id; body.append(l, type); }
    const input = el("textarea"); input.id = "candidatePoolInput"; input.rows = 5; input.maxLength = 26000; input.spellcheck = false;
    input.placeholder = "输入 1–200 个 ID，可用换行、逗号或空格分隔，重复 ID 自动合并";
    const inputLabel = el("label", isDrama ? "剧 ID 或资源 ID" : "素材 ID"); inputLabel.htmlFor = input.id;
    const status = el("p", "正在读取模板…"); status.setAttribute("role", "status"); status.style.whiteSpace = "pre-wrap";
    const resultBox = el("div"); body.append(inputLabel, input, status, resultBox);
    const foot = el("div", "", "dialog-foot"), close = el("button", "关闭", "button"), submit = el("button", "确认发布", "button primary");
    close.type = submit.type = "button"; submit.disabled = true; foot.append(close, submit); dialog.append(head, body, foot); document.body.append(dialog); dialog.showModal();
    let busy = false, done = false, draft = null, key = "", version = 0;
    function frozen(value) { input.readOnly = value; type.disabled = value; }
    function save() { sessionStorage.setItem(key, JSON.stringify(draft)); }
    function show(result) {
      done = true; submit.hidden = true; resultBox.replaceChildren();
      status.textContent = isX
        ? `运行 ${result.run_id} 已创建：候选池包含 ${result.requested_candidates} 个 ID，按模板为 ${result.target_channels} 个频道执行一轮。实际选材、跳过原因和发布进度请查看记录。`
        : `运行 ${result.run_id} 已创建：候选池包含 ${result.requested_candidates} 个 ID，已排队 ${result.queued} 个 Page，跳过 ${result.skipped} 个 Page。每个 Page 最多一条。`;
      const link = el("a", "查看发布记录", "button"); link.href = records + "?run_id=" + encodeURIComponent(result.run_id); resultBox.append(link);
      const again = el("button", "发起新的一轮", "button"); again.type = "button";
      again.onclick = () => { sessionStorage.removeItem(key); dialog.close(); void open(platform, templateId, kind); };
      resultBox.append(again);
    }
    function fbNotice(message, planId, runId, warning = false) {
      const panel = document.getElementById("planReceipt");
      if (panel) {
        const link = el("a", planId ? "查看处理进度" : "查看发布记录", "button small link-button");
        const params = new URLSearchParams({template_id: templateId, trigger_type: "manual"});
        if (planId) params.set("plan_id", planId);
        else if (runId) params.set("run_id", runId);
        link.href = records + "?" + params;
        panel.hidden = false;
        panel.replaceChildren(document.createTextNode(message + "  "), link);
      }
      window.FBAutoPublishUI?.showToast(message, warning);
    }
    function clearFbDraft() {
      try {
        const current = JSON.parse(sessionStorage.getItem(key));
        if (current?.request?.operation_id === draft.request.operation_id) sessionStorage.removeItem(key);
      } catch (_) { /* The original operation remains safe to verify. */ }
    }
    close.onclick = () => { if (!busy || !isX) dialog.close(); };
    dialog.addEventListener("cancel", event => { if (busy && isX) event.preventDefault(); });
    dialog.addEventListener("close", () => dialog.remove());
    try {
      const [auth, data] = await Promise.all([json("/api/auth/status"), json(`${base}/templates/${templateId}`)]);
      if (!auth.authenticated || !auth.user?.user_id) throw Error("请先登录");
      const item = data.template || data.item || data; version = Number(item.version || item.current_version);
      if (!Number.isInteger(version) || version <= 0) throw Error("模板版本读取失败，请刷新后重试");
      title.textContent = label + " · " + (item.name || templateId);
      key = ["candidate-pool-v1", platform, kind, auth.user.tenant_key, auth.user.user_id, templateId].join(":");
      const saved = sessionStorage.getItem(key);
      if (saved) {
        draft = JSON.parse(saved); input.value = draft.request.candidate_pool.ids.join("\n"); type.value = draft.request.candidate_pool.id_type || "content_id"; frozen(true);
        if (draft.result) show(draft.result);
        else { status.textContent = "上次提交结果尚未确认，重试只核对同一轮任务。"; submit.textContent = "重试确认"; }
      } else {
        const legacyKey = isDrama ? ["hit-drama-v1", platform, auth.user.tenant_key, auth.user.user_id, templateId].join(":")
          : isX ? ["x-hit-material-v1", auth.user.tenant_key, auth.user.user_id, templateId].join(":") : "fb-hit-material:" + [auth.user.tenant_key, auth.user.user_id].join(":") + ":" + templateId;
        const legacy = sessionStorage.getItem(legacyKey);
        if (legacy && !JSON.parse(legacy).result) {
          status.textContent = "检测到旧版尚未确认的提交，请先在发布记录中核对已有任务。本窗口不会继续逐 ID 创建旧版任务。";
          const link = el("a", "查看发布记录", "button"); link.href = records; resultBox.append(link); done = true;
          const clear = el("button", "已核对记录，开始新的一轮", "button"); clear.type = "button";
          clear.onclick = () => { sessionStorage.removeItem(legacyKey); dialog.close(); void open(platform, templateId, kind); }; resultBox.append(clear);
        } else status.textContent = isX ? "确认后只创建一轮任务；实际选择数量由符合模板条件的频道数决定。"
          : "提交后由后台筛选并创建一轮任务，可在发布记录查看进度。";
      }
      submit.disabled = done; input.focus();
    } catch (error) { status.textContent = error.message; }
    submit.onclick = async () => {
      if (busy || done || !version) return;
      if (!draft) {
        const ids = [...new Set(input.value.split(/[\s,，;；]+/).filter(Boolean))];
        const pattern = !isDrama ? /^[1-9][0-9]{0,30}$/ : type.value === "resource_id" ? /^(?:[1-9][0-9]{0,30}|[A-Za-z][A-Za-z0-9_-]{0,63})$/ : /^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/;
        if (!ids.length || ids.length > 200 || ids.some(id => !pattern.test(id))) { status.textContent = "请输入 1–200 个格式正确的 ID。"; return; }
        const operation = crypto.randomUUID().replaceAll("-", "");
        draft = {request: {expected_version: version, candidate_pool: {kind, ids, ...(isDrama ? {id_type: type.value} : {})},
          ...(isX ? {idempotency_key: operation, confirmed: true} : {operation_id: operation})}};
        try { save(); } catch (_) { draft = null; status.textContent = "浏览器无法保存本次提交，请允许本站存储后重试。"; return; }
      }
      busy = true; frozen(true); submit.disabled = true; close.disabled = isX;
      status.textContent = isX ? "正在提交候选池…" : "正在提交，等待后台接收。可关闭此窗口。";
      try {
        const action = isX ? "submissions" : "run-now";
        const result = await json(`${base}/templates/${templateId}/${action}`, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(draft.request),
          ...(!isX ? {signal: AbortSignal.timeout(15000)} : {})});
        if (isX) {
          if (result.ok !== true || !result.submission_id) throw Error("未取得提交回执");
          done = true;
          try { sessionStorage.removeItem(key); } catch (_) { /* Retrying uses the same submission key. */ }
          dialog.close();
          let notice = document.getElementById("candidateSubmissionNotice");
          if (!notice) {
            notice = el("p"); notice.id = "candidateSubmissionNotice"; notice.setAttribute("role", "status");
            (document.getElementById("pageRoot") || document.body).prepend(notice);
          }
          const link = el("a", "查看提交进度");
          link.href = records + "?submission_id=" + encodeURIComponent(result.submission_id);
          notice.replaceChildren(document.createTextNode(`提交 #${result.submission_id} 已受理。 `), link);
          window.XAutoPublish?.showToast("已提交后台处理，可继续操作");
          return;
        }
        const planId = Number(result.due_slot_id), runId = Number(result.run_id);
        const hasPlan = Number.isSafeInteger(planId) && planId > 0;
        const hasRun = Number.isSafeInteger(runId) && runId > 0;
        // A legacy run receipt may be returned when recovering a pre-upgrade draft.
        if (result.ok !== true || (!hasPlan && !hasRun) ||
            ((hasPlan || result.operation_id) && result.operation_id !== draft.request.operation_id)) {
          throw Error("未取得本次提交回执");
        }
        done = true;
        clearFbDraft();
        dialog.close();
        const failed = ["failed", "cancelled", "missed"].includes(result.status);
        const message = failed ? label + "计划 #" + planId + " 未完成，请查看记录。"
          : hasRun ? label + "批次 #" + runId + " 已创建。"
          : label + "计划 #" + planId + " 已提交后台处理，可继续操作。";
        fbNotice(message, hasPlan ? planId : null, hasRun ? runId : null, failed);
      } catch (error) {
        const rejected = new Set(["invalid_request", "candidate_pool_invalid", "hit_drama_not_found", "candidate_pool_operation_conflict", "x_auto_template_version_conflict", "fb_auto_version_conflict", "x_auto_live_gates_closed", "fb_auto_live_gate_closed", "fb_auto_prebuild_gate_closed"]);
        if (rejected.has(error.code) || (!isX && error.code === "hit_drama_operation_conflict")) {
          if (isX) sessionStorage.removeItem(key);
          else clearFbDraft();
          draft = null; frozen(false); submit.textContent = "确认发布"; status.textContent = error.message;
        } else {
          submit.textContent = "重试确认";
          status.textContent = (error.name === "TimeoutError" ? "等待回执超时" : error.message) + "。结果尚未确认，请重试核对同一轮任务。";
        }
        if (!isX && !dialog.open) fbNotice(label + " · " + status.textContent, null, null, true);
      } finally { busy = false; submit.disabled = done; close.disabled = false; }
    };
  }
  window.CandidatePoolPublish = {open};
  window.HitDramaPublish = {open: (platform, templateId) => open(platform, templateId, "drama")};
  window.HitMaterialPublish = {open: templateId => open("x", templateId, "material")};
})();
