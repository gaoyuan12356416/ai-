(() => {
  "use strict";
  const el = (id) => document.getElementById(id);
  const base = "/api/tt-accounts/manual/";
  const flags = [
    "allow_comment",
    "allow_duet",
    "allow_stitch",
    "brand_organic_toggle",
    "brand_content_toggle",
    "is_aigc",
  ];
  const flagNames = [
    "允许评论",
    "允许合拍",
    "允许拼接",
    "推广自己的品牌",
    "品牌合作",
    "AI 生成内容",
  ];
  const statuses = {
    queued: "待提交",
    sending: "正在提交",
    reconciling: "TikTok 处理中",
    published: "已发布",
    failed: "失败",
    unknown: "结果待核对，请勿重发",
  };
  let home = {},
    actorKey = "",
    results = new Map(),
    generation = 0,
    busy = false,
    pollTimer,
    historyVersion = 0;
  const node = (tag, text, cls) => {
    const n = document.createElement(tag);
    n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };
  const secs = (value) => {
    const s = Math.ceil(value);
    return Math.floor(s / 60) + " 分 " + (s % 60) + " 秒";
  };
  function notice(msg = "", error = false) {
    el("notice").textContent = msg;
    el("notice").classList.toggle("error", error);
  }
  async function api(url, options = {}) {
    const response = await fetch(url, {
      cache: "no-store",
      credentials: "same-origin",
      ...options,
    });
    let data;
    try {
      data = await response.json();
    } catch (_) {
      throw Error("请求失败（HTTP " + response.status + "）");
    }
    if (!response.ok) throw Error(data.message || data.error || "请求失败");
    return data;
  }
  const post = (path, body) =>
    api(base + path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  const selected = () =>
    Array.from(
      el("accounts").querySelectorAll("input:checked"),
      (n) => n.value,
    );
  const media = () =>
    (home.media || []).find((m) => m.id === el("media").value);
  const account = (id) => (home.accounts || []).find((a) => a.id === id);
  const handle = (id) => {
    const a = account(id);
    return (a && (a.username ? "@" + a.username : a.display_name)) || id;
  };
  function policy() {
    return Object.assign(
      { privacy_level: "PUBLIC_TO_EVERYONE", caption: el("caption").value },
      Object.fromEntries(flags.map((k) => [k, el(k).checked])),
    );
  }
  function mismatch(info) {
    return ["comment", "duet", "stitch"].some(
      (k) => el("allow_" + k).checked && info[k + "_disabled"],
    );
  }
  function invalidate() {
    generation++;
    results.clear();
    el("checks").replaceChildren();
    buttons();
  }
  function buttons() {
    const ids = selected();
    el("check").disabled = busy || !media() || !ids.length;
    el("review").disabled =
      busy ||
      !media() ||
      !el("caption").value.trim() ||
      !ids.length ||
      !ids.every((id) => {
        const r = results.get(id);
        return r && r.allowed && !mismatch(r.settings);
      });
  }
  function showChecks() {
    el("checks").replaceChildren();
    for (const id of selected()) {
      const r = results.get(id);
      if (!r) continue;
      const ok = r.allowed && !mismatch(r.settings);
      const msg =
        r.error ||
        "账号上限 " +
          secs(r.limit) +
          "，素材 " +
          secs(r.seconds) +
          (r.allowed
            ? ok
              ? "，可发布"
              : "，互动设置与账号不符"
            : "，超出上限");
      el("checks").append(
        node("div", handle(id) + " · " + msg, "row " + (ok ? "ok" : "bad")),
      );
    }
    buttons();
  }
  function showMedia() {
    const m = media(),
      v = el("video");
    v.pause();
    if (m) {
      v.src = m.url;
    } else {
      v.removeAttribute("src");
      v.load();
    }
    v.hidden = !m;
    el("emptyVideo").hidden = !!m;
    el("duration").textContent = m ? "实际时长 " + secs(m.seconds) : "";
    invalidate();
  }
  async function loadData(mid) {
    const previous = mid || el("media").value,
      ids = new Set(selected());
    home = await api(base + "home");
    el("accounts").replaceChildren();
    for (const a of home.accounts.filter((a) => a.status !== "disconnected")) {
      const label = node("label", ""),
        input = document.createElement("input");
      input.type = "checkbox";
      input.value = a.id;
      input.checked = ids.has(a.id);
      input.disabled = !a.scopes.includes("video.publish");
      label.append(
        input,
        document.createTextNode(
          handle(a.id) + (input.disabled ? "（缺少发布权限）" : ""),
        ),
      );
      el("accounts").append(label);
    }
    if (!el("accounts").childElementCount)
      el("accounts").append(node("p", "请先授权一个 TikTok 账号。"));
    el("media").replaceChildren(new Option("请选择素材", ""));
    for (const m of home.media)
      el("media").add(new Option(m.name + " · " + secs(m.seconds), m.id));
    el("media").value = home.media.some((m) => m.id === previous)
      ? previous
      : "";
    el("catalogButton").hidden = !home.catalog_allowed;
    showMedia();
    await history(home.history);
  }
  async function history(ids) {
    const version = ++historyVersion;
    clearTimeout(pollTimer);
    if (!ids) ids = (await api(base + "home")).history;
    const box = document.createDocumentFragment();
    let pending = false;
    if (!ids.length) box.append(node("p", "暂无手动发布记录。"));
    for (const id of ids) {
      const b = await api(base + "detail?batch=" + encodeURIComponent(id));
      if (version !== historyVersion) return;
      const line = node("div", "", "result");
      line.append(
        node(
          "strong",
          b.name + " · " + new Date(b.created * 1000).toLocaleString(),
        ),
        node("p", b.caption),
      );
      for (const t of b.items) {
        pending =
          pending || ["queued", "sending", "reconciling"].includes(t.state);
        const receipt = t.publish_id ? " · 回执 " + t.publish_id : "";
        const postIds =
          t.post_ids && t.post_ids.length
            ? " · 作品 " + t.post_ids.join(", ")
            : "";
        line.append(
          node(
            "div",
            "@" +
              t.username +
              " · " +
              (statuses[t.state] || t.state) +
              receipt +
              postIds +
              (t.error ? " · " + t.error : ""),
            "row",
          ),
        );
      }
      box.append(line);
    }
    if (version !== historyVersion) return;
    el("history").replaceChildren(box);
    if (pending)
      pollTimer = setTimeout(
        () => history().catch((e) => notice(e.message, true)),
        15000,
      );
  }
  async function runCheck() {
    if (busy) return;
    const m = media(),
      ids = selected();
    if (!m || !ids.length) return;
    invalidate();
    const gen = generation;
    busy = true;
    buttons();
    try {
      for (const id of ids) {
        try {
          const r = await post("preview", { media: m.id, account: id });
          if (gen !== generation) return;
          results.set(id, r);
        } catch (e) {
          if (gen !== generation) return;
          results.set(id, { error: e.message, allowed: false, settings: {} });
        }
        showChecks();
      }
    } finally {
      busy = false;
      buttons();
    }
  }
  async function searchCatalog() {
    const d = await api(
      base + "catalog?q=" + encodeURIComponent(el("query").value),
    );
    el("catalog").replaceChildren();
    for (const m of d.items) {
      const row = node(
        "div",
        m.material_id + " · " + m.name + " · " + secs(m.seconds),
        "row",
      );
      const b = node("button", "选用");
      b.type = "button";
      b.onclick = async () => {
        b.disabled = true;
        try {
          const imported = await post("import", { task: m.task });
          await loadData(imported.id);
          el("catalogBox").hidden = true;
        } catch (e) {
          notice(e.message, true);
        } finally {
          b.disabled = false;
        }
      };
      row.append(b);
      el("catalog").append(row);
    }
    if (!d.items.length)
      el("catalog").append(
        node("p", "没有匹配的已准备素材。也可导入本地 MP4。"),
      );
  }
  async function upload() {
    const file = el("file").files[0];
    if (!file) return;
    if (file.size > 1024 ** 3) {
      notice("单个 MP4 须在 1 GB 以内。", true);
      return;
    }
    busy = true;
    buttons();
    el("file").disabled = true;
    notice("正在导入并校验视频…");
    try {
      const m = await api(base + "upload", {
        method: "POST",
        headers: {
          "Content-Type": "video/mp4",
          "X-TT-Manual-Upload": "1",
          "X-TT-File-Name": encodeURIComponent(file.name),
        },
        body: file,
      });
      await loadData(m.id);
      notice("视频已加入个人素材库。");
    } catch (e) {
      notice(e.message, true);
    } finally {
      el("file").value = "";
      el("file").disabled = false;
      busy = false;
      buttons();
    }
  }
  function review() {
    if (el("review").disabled) return;
    const extra = flags
      .filter((k) => el(k).checked)
      .map((k) => flagNames[flags.indexOf(k)]);
    el("summary").textContent = [
      media().name + " · " + secs(media().seconds),
      selected().map(handle).join("、"),
      "公开发布",
      extra.join("、") || "互动及内容声明均未勾选",
      el("caption").value,
    ].join("\n\n");
    el("consent").checked = false;
    el("send").disabled = true;
    el("confirmBox").showModal();
  }
  async function send() {
    if (busy || !el("consent").checked || el("review").disabled) return;
    busy = true;
    buttons();
    el("send").disabled = true;
    el("cancel").disabled = true;
    try {
      const payload = {
        accounts: selected().sort(),
        media: media().id,
        policy: policy(),
        consent: true,
      };
      const signature = JSON.stringify(payload);
      let prior = JSON.parse(sessionStorage.getItem(actorKey) || "null");
      if (!prior || prior.signature !== signature) {
        prior = { signature, key: crypto.randomUUID() };
        sessionStorage.setItem(actorKey, JSON.stringify(prior));
      }
      const b = await post("submit", { ...payload, request_key: prior.key });
      el("confirmBox").close();
      invalidate();
      document
        .querySelectorAll("#accounts input:checked")
        .forEach((n) => (n.checked = false));
      notice("已确认，批次 " + b.id + "。各账号结果见个人发布记录。");
      await history();
      sessionStorage.removeItem(actorKey);
    } catch (e) {
      el("confirmBox").close();
      notice(e.message, true);
    } finally {
      busy = false;
      el("cancel").disabled = false;
      buttons();
    }
  }
  async function init() {
    const auth = await api("/api/ui/topbar");
    await window.QuickNav.render({
      container: "#quickNav",
      auth,
      activeKey: "ttManualPublish",
    });
    window.UiTopbar.render({
      auth,
      userCard: "#userCard",
      authButton: "#authButton",
      refreshButton: "#refreshPage",
    });
    el("authButton").onclick = () =>
      window.UiTopbar.handleAuthAction({ auth, api });
    if (!auth.authenticated) {
      notice("请先登录 AI 后台。");
      return;
    }
    actorKey =
      "tt-manual-confirm:" + auth.user.tenant_key + ":" + auth.user.user_id;
    await loadData();
    el("workspace").hidden = false;
    const result = new URLSearchParams(location.search).get("oauth");
    notice(
      result === "success"
        ? "账号授权已保存，请勾选本次发布账号。"
        : result
          ? "本次授权未完成。"
          : "",
      !!result && result !== "success",
    );
    if (result) window.history.replaceState({}, "", location.pathname);
  }
  el("authorize").onclick = async () => {
    try {
      el("authorize").disabled = true;
      const d = await post("authorize", {});
      const url = new URL(d.authorization_url);
      if (
        url.origin !== "https://www.tiktok.com" ||
        url.pathname.replace(/\/$/, "") !== "/v2/auth/authorize"
      )
        throw Error("授权地址无效");
      location.assign(url.href);
    } catch (e) {
      el("authorize").disabled = false;
      notice(e.message, true);
    }
  };
  el("accounts").onchange = invalidate;
  el("media").onchange = showMedia;
  el("file").onchange = upload;
  el("caption").oninput = () => {
    el("count").textContent = el("caption").value.length + " / 2200";
    buttons();
  };
  flags.forEach((k) => (el(k).onchange = showChecks));
  el("check").onclick = runCheck;
  el("review").onclick = review;
  el("cancel").onclick = () => el("confirmBox").close();
  el("consent").onchange = () => (el("send").disabled = !el("consent").checked);
  el("send").onclick = send;
  el("loadHistory").onclick = () =>
    history().catch((e) => notice(e.message, true));
  el("catalogButton").onclick = () => {
    el("catalogBox").hidden = !el("catalogBox").hidden;
    if (!el("catalogBox").hidden)
      searchCatalog().catch((e) => notice(e.message, true));
  };
  el("search").onsubmit = (e) => {
    e.preventDefault();
    searchCatalog().catch((ex) => notice(ex.message, true));
  };
  init().catch((e) => notice(e.message, true));
})();
