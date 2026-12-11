(() => {
  "use strict";
  const actions = document.querySelector("main header .top-actions");
  if (!actions || document.body.dataset.fbView !== "pages") return;
  const label = document.createElement("label");
  label.className = "check";
  label.title = "对本后台所有 Page 生效，按帖子发布时间的设置执行";
  const input = document.createElement("input");
  input.type = "checkbox";
  input.disabled = true;
  input.indeterminate = true;
  label.append(input, "发布时添加 AI 标签");
  const status = document.createElement("span");
  status.className = "helper";
  status.setAttribute("role", "status");
  actions.prepend(label, status);

  async function sync(save) {
    input.disabled = true;
    status.textContent = save ? "保存中…" : "";
    try {
      const response = await fetch("/api/story-copy/fb_ai_label", save ? {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: input.checked })
      } : { credentials: "same-origin", cache: "no-store" });
      const value = await response.json();
      if (!response.ok || typeof value.enabled !== "boolean") throw new Error();
      input.checked = value.enabled;
      input.indeterminate = false;
      input.disabled = !value.editable;
      status.textContent = save ? "已保存" : "";
    } catch {
      input.indeterminate = true;
      const retry = document.createElement("button");
      retry.className = "button small";
      retry.type = "button";
      retry.textContent = "重新读取";
      retry.onclick = () => sync(false);
      status.replaceChildren("设置待核对 ", retry);
    }
  }
  input.onchange = () => sync(true);
  sync(false);
})();
