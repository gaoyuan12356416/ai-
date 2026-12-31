(function () {
  "use strict";
  const el = id => document.getElementById(id);
  const state = { auth:null, config:null, accounts:[], busy:false };
  const commentScopes = ["comment.list", "comment.list.manage"];
  const hasComments = item => commentScopes.every(scope => item.scopes?.includes(scope));
  const escapeHtml = value => String(value == null ? "" : value).replace(/[&<>"']/g, char => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));
  const formatTime = value => value ? new Date(Number(value) * 1000).toLocaleString("zh-CN", {hour12:false}) : "—";
  const statuses = {active:["已连接","active"], expired:["待续期","expired"], scope_missing:["需要补充权限","scope_missing"], error:["校验待处理","error"], disconnected:["已解除授权","disconnected"]};
  const errors = {
    invalid_state:"授权链接已失效或浏览器会话不匹配，请从此页重新发起授权。",
    invalid_auth_code:"TikTok 未返回有效的授权码，请重新发起授权。",
    invalid_token_response:"TikTok 返回的授权信息不完整，请重新授权。",
    identity_mismatch:"TikTok 返回的账号身份不匹配，请重新授权。",
    reauth_required:"授权已失效，请重新登录并授权此账号。",
    tiktok_connection_error:"暂时无法连接 TikTok，可稍后再次校验。",
    tiktok_api_error:"TikTok API 校验失败，请联系管理员核对请求编号。",
    service_unavailable:"TT 账号服务暂不可用，请稍后重试。"
  };
  async function api(path, options = {}) {
    const response = await fetch(path, {credentials:"same-origin", cache:"no-store", ...options, headers:{"Content-Type":"application/json", ...(options.headers || {})}});
    let payload;
    try { payload = await response.json(); } catch (_) { throw new Error(`HTTP ${response.status}`); }
    if (!response.ok) throw new Error(payload.message || payload.error || `HTTP ${response.status}`);
    return payload;
  }
  function toast(message) {
    el("toast").textContent = message; el("toast").classList.add("show");
    clearTimeout(toast.timer); toast.timer = setTimeout(() => el("toast").classList.remove("show"), 4500);
  }
  function showOauthNotice() {
    const params = new URLSearchParams(location.search), result = params.get("oauth");
    if (!result) return;
    el("oauthNotice").classList.toggle("error", !["success", "direct_post_success"].includes(result));
    el("oauthNoticeText").textContent = result === "success"
      ? "TikTok 授权已保存，账号已归属当前后台用户。请查看下方账号信息和校验状态。"
      : result === "direct_post_success" ? "Direct Post 已授权，可在下方查看 TikTok 返回的账号和时长上限。"
      : result === "direct_post_pending" ? "Direct Post 授权已保存，时长查询尚未成功。请查看下方记录并重新查询。"
      : result === "declined" ? "本次 TikTok 授权已取消，未新增账号。"
      : errors[params.get("reason")] || "TikTok 授权未完成，请重新发起授权。";
    el("oauthNotice").classList.remove("hidden");
    history.replaceState({}, "", location.pathname);
  }
  function renderConfig() {
    const config = state.config || {};
    el("configChips").innerHTML = `<span class="chip">应用：${escapeHtml(config.oauth_app_name || "盈量ai后台")}</span><span class="chip">OAuth：${config.configured ? "已配置" : "未配置"}</span><span class="chip">授权归属：当前后台用户</span>`;
    el("authorizeAccount").disabled = !config.configured || state.busy;
    el("authorizeComments").disabled = !config.configured || state.busy;
    el("directAuthorize").disabled = !config.direct_post_configured || state.busy;
    el("directStatus").textContent = config.direct_post_configured
      ? "授权后会自动查询一次，也可手动获取最新上限。"
      : "待配置 TikTok for Developers 应用。管理员需在应用中启用 Direct Post 并配置开发者凭据。";
  }
  function renderStats() {
    const connected = state.accounts.filter(item => item.status !== "disconnected");
    el("commentStatus").textContent = "我的账号中有 " + connected.filter(hasComments).length + " / " + connected.length +
      " 个已授予评论权限。授权后可在评论巡检页查看实际读取结果。";
    el("totalCount").textContent = state.accounts.filter(item => item.status !== "disconnected").length;
    el("activeCount").textContent = state.accounts.filter(item => item.status === "active").length;
    el("attentionCount").textContent = state.accounts.filter(item => !["active", "disconnected"].includes(item.status)).length;
    el("latestUpdate").textContent = formatTime(Math.max(0, ...state.accounts.map(item => item.updated_at || 0)));
  }
  function renderRows() {
    if (!state.accounts.length) {
      el("accountRows").innerHTML = '<tr><td colspan="7" class="empty">你还没有授权 TikTok 账号。点击右上角“登录 / 重新授权 TikTok 账号”开始。</td></tr>'; return;
    }
    el("accountRows").innerHTML = state.accounts.map(item => {
      const status = statuses[item.status] || ["待校验", "error"];
      const username = item.username ? "@" + item.username.replace(/^@/, "") : "TikTok 账号";
      const scopes = (item.scopes || []).map(scope => `<span class="chip scope">${escapeHtml(scope)}</span>`).join("") || "—";
      const comments = item.status === "disconnected" ? "" :
        `<div class="subtle">${hasComments(item) ? "已授予评论权限" : "未完整授权评论巡检"}</div>`;
      const tokenState = item.status === "disconnected" ? "已清除" : item.access_expires_at > Date.now()/1000 ? "有效" : "已到期";
      const renewal = item.refresh_available ? "校验时自动续期" : "需要重新登录授权才能续期";
      const check = item.last_error ? `<div class="error-text">${escapeHtml(errors[item.last_error] || "校验失败，请重试")}</div>${item.request_id ? `<div class="subtle">请求编号：${escapeHtml(item.request_id)}</div>` : ""}` : "";
      const actions = item.status === "disconnected" ? '' : `<button class="button small" data-verify-id="${escapeHtml(item.id)}">校验状态</button><button class="button small danger" data-disconnect-id="${escapeHtml(item.id)}">解除授权</button>`;
      return `<tr><td><div class="account"><div class="account-avatar">TT</div><div><strong>${escapeHtml(item.display_name)}</strong><span>${escapeHtml(username)}</span></div></div></td>
        <td><span class="status ${status[1]}">${status[0]}</span>${comments}</td><td><div class="scope-list">${scopes}</div></td>
        <td>首次：${escapeHtml(formatTime(item.first_authorized_at))}<div class="subtle">最近：${escapeHtml(formatTime(item.last_authorized_at))}</div></td>
        <td>${tokenState}<div class="subtle">到期：${escapeHtml(formatTime(item.access_expires_at))}</div><div class="subtle">${renewal}</div></td>
        <td>${escapeHtml(formatTime(item.last_verified_at))}${check}</td>
        <td><div class="row-actions">${actions}<button class="button small" data-reauthorize>重新授权</button></div></td></tr>`;
    }).join("");
  }
  async function loadData() {
    el("accountRows").innerHTML = '<tr><td colspan="7" class="empty">正在加载…</td></tr>';
    try {
      const [config, result] = await Promise.all([api("/api/tt-accounts/config"), api("/api/tt-accounts")]);
      state.config = config; state.accounts = Array.isArray(result.items) ? result.items : [];
      renderConfig(); renderStats(); renderRows();
      const direct = result.direct_post_items || [];
      el("directRows").innerHTML = direct.map(item => {
        const seconds = item.max_seconds;
        const limit = Number.isInteger(seconds) && seconds > 0 ? Math.floor(seconds / 60) + " 分 " + seconds % 60 + " 秒（" + seconds + " 秒）" : "待查询";
        return `<tr><td>${item.username ? "@" + escapeHtml(item.username.replace(/^@/, "")) : "待核实账号"}</td><td>${limit}</td><td>${escapeHtml(item.last_error || formatTime(item.checked))}</td><td><button class="button small" data-direct="verify" data-id="${escapeHtml(item.id)}">查询时长</button> <button class="button small danger" data-direct="disconnect" data-id="${escapeHtml(item.id)}">解除授权</button></td></tr>`;
      }).join("") || '<tr><td colspan="4" class="empty">当前后台用户还没有 Direct Post 授权记录。</td></tr>';
    } catch (error) {
      el("accountRows").innerHTML = `<tr><td colspan="7" class="empty">加载失败：${escapeHtml(error.message)}</td></tr>`;
      toast(error.message);
    }
  }
  async function authorize(mode = "publish") {
    if (state.busy) return;
    state.busy = true; renderConfig();
    try {
      const result = await api(mode === "direct" ? "/api/tt-accounts/direct-post/authorize" : "/api/tt-accounts/authorize", {method:"POST", body:"{}"});
      const url = new URL(result.authorization_url);
      if (url.protocol !== "https:" || url.hostname !== "www.tiktok.com" || url.pathname.replace(/\/$/, "") !== "/v2/auth/authorize") throw new Error("授权地址不正确");
      if (mode === "comments") {
        // Preserve the server-issued one-time state, account binding and normal publishing scopes.
        const requested = (url.searchParams.get("scope") || "").split(",");
        if (!requested.includes("video.publish") || !url.searchParams.get("state") ||
            url.searchParams.get("client_key") !== String(state.config.client_id) ||
            url.searchParams.get("redirect_uri") !== state.config.callback_url) throw new Error("请刷新页面核对 TikTok 授权配置。");
        url.searchParams.set("scope", [...new Set([...requested, "video.list", ...commentScopes])].join(","));
      }
      location.assign(url.href);
    } catch (error) { state.busy = false; renderConfig(); toast(error.message); }
  }
  async function action(id, operation, button) {
    if (operation === "disconnect" && !confirm("确认解除这个 TikTok 账号的授权？后台会请求 TikTok 撤销授权，并在成功后清除保存的凭据。需要使用时可重新登录授权。")) return;
    button.disabled = true;
    try {
      await api(`/api/tt-accounts/${encodeURIComponent(id)}/${operation}`, {method:"POST", body:"{}"});
      toast(operation === "verify" ? "账号状态校验完成" : "已解除 TikTok 授权");
    } catch (error) { toast(error.message); }
    finally { await loadData(); }
  }
  async function init() {
    try { state.auth = await api("/api/ui/topbar"); }
    catch (_) { state.auth = {authenticated:false, login_url:"/api/auth/feishu/login"}; }
    await window.QuickNav.render({container:"#quickNav", auth:state.auth, activeKey:"ttAccounts"});
    window.UiTopbar.render({auth:state.auth, userCard:"#userCard", authButton:"#authButton", refreshButton:"#refreshPage"});
    el("authButton").addEventListener("click", () => window.UiTopbar.handleAuthAction({auth:state.auth, api}));
    const user = state.auth && state.auth.user;
    if (!(state.auth.authenticated && user)) { el("loginGate").classList.remove("hidden"); return; }
    if (!(user.is_admin || user.permissions && user.permissions.tt_accounts)) { el("permissionGate").classList.remove("hidden"); return; }
    el("pageRoot").classList.remove("hidden"); showOauthNotice(); await loadData();
    if (location.hash === "#comment-auth") el("comment-auth").scrollIntoView({block:"center"});
  }
  el("authorizeAccount").addEventListener("click", () => authorize());
  el("authorizeComments").addEventListener("click", () => authorize("comments"));
  el("directAuthorize").addEventListener("click", () => authorize("direct"));
  el("directRows").addEventListener("click", async event => {
    const button = event.target.closest("[data-direct]");
    if (!button) return;
    const operation = button.dataset.direct;
    if (operation === "disconnect" && !confirm("解除这个账号的 Direct Post 授权？")) return;
    button.disabled = true;
    try {
      await api(`/api/tt-accounts/direct-post/${encodeURIComponent(button.dataset.id)}/${operation}`, {method:"POST", body:"{}"});
      toast(operation === "verify" ? "已获取 TikTok 的最新时长上限" : "已解除 Direct Post 授权");
    } catch (error) { toast(error.message); }
    finally { await loadData(); }
  });
  el("reloadAccounts").addEventListener("click", loadData);
  el("dismissNotice").addEventListener("click", () => el("oauthNotice").classList.add("hidden"));
  el("accountRows").addEventListener("click", event => {
    if (event.target.closest("[data-reauthorize]")) { authorize(); return; }
    const verify = event.target.closest("[data-verify-id]");
    const disconnect = event.target.closest("[data-disconnect-id]");
    if (verify) action(verify.dataset.verifyId, "verify", verify);
    if (disconnect) action(disconnect.dataset.disconnectId, "disconnect", disconnect);
  });
  init();
})();
