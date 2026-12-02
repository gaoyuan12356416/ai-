"use strict";
// Exercise the actual async page refresh with independent endpoint failures.
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");
const elements = new Map();
const document = {
  hidden: false, addEventListener() {},
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, {
      value: "", innerHTML: "", textContent: "", hidden: false, disabled: false,
      selectedOptions: [{ textContent: "今天" }],
      classList: { toggle() {}, add() {}, remove() {} },
      closest() { return { querySelector() { return {}; } }; },
    });
    return elements.get(id);
  },
};
const el = id => document.getElementById(id);
let failed = "", count = 862, generated = "2026-12-02T06:34:00Z";
const common = () => ({ generated_at: generated, collected_at: "2026-12-02T01:51:00Z", scope: "all", allowed_channels: ["fb"], warnings: [] });
const context = {
  document, window: { addEventListener() {} }, location: { origin: "https://fixture.invalid" },
  URL, URLSearchParams, console, setTimeout, clearTimeout, setInterval() { return 1; }, clearInterval() {},
  UiTopbar: { render() {} }, QuickNav: { render() {} },
  async fetch(url) {
    if (url === "/api/ui/topbar") return { ok: true, json: async () => ({ authenticated: true, user: { is_admin: true } }) };
    const view = new URL(url, "https://fixture.invalid").pathname.split("/").pop();
    if (view === failed) return { ok: false, status: 503, json: async () => ({ message: "监测服务暂不可用，保留上次数据" }) };
    let data = { ...common(), items: [], processes: [] };
    if (view === "summary") data = { ...common(), queue_state_version: 1,
      window: { start: "2026-12-01T16:00:00Z", end: generated },
      totals: { prepared: count }, channels: [{ channel: "fb", stage: "prepare", completed: count }], sources: [] };
    if (view === "workers") data.items = [{ host_id: "cpu-main", last_seen_at: generated,
      stages: [{ stage: "prepare", completed_today: count }] }];
    return { ok: true, json: async () => data };
  },
};
const root = path.resolve(__dirname, "..");
vm.runInNewContext(fs.readFileSync(path.join(root, "static/pipeline-monitor.js"), "utf8"), context);
(async () => {
  for (let i = 0; i < 100 && !el("pmChannelRows").innerHTML; i++) await new Promise(setImmediate);
  assert.match(el("pmTotals").innerHTML, /862/);
  assert.match(el("pmUpdated").textContent, /14:34:00/);
  assert.match(el("pmWorkerWindowLabel").textContent, /全站渠道.*14:34:00/);
  assert.match(el("pmWorkers").innerHTML, /完成数来自任务回执/);
  failed = "summary"; count = 900; generated = "2026-12-02T06:40:00Z";
  await el("pmRefresh").onclick();
  assert.match(el("pmTotals").innerHTML, /862/);
  assert.match(el("pmWorkers").innerHTML, /900/);
  assert.match(el("pmWindowLabel").textContent, /14:34:00.*刷新失败，保留旧数据/);
  assert.match(el("pmWorkerWindowLabel").textContent, /14:40:00/);
  assert.doesNotMatch(el("pmWorkerWindowLabel").textContent, /刷新失败/);
  assert.match(el("pmError").textContent, /渠道汇总/);
  failed = "workers"; count = 901; generated = "2026-12-02T06:41:00Z";
  await el("pmRefresh").onclick();
  assert.doesNotMatch(el("pmWindowLabel").textContent, /刷新失败/);
  assert.match(el("pmWindowLabel").textContent, /14:41:00/);
  assert.match(el("pmWorkerWindowLabel").textContent, /14:40:00.*刷新失败，保留旧数据/);
  assert.match(el("pmWorkers").innerHTML, /900/);
  failed = "";
  await el("pmRefresh").onclick();
  assert.doesNotMatch(el("pmWorkerWindowLabel").textContent, /刷新失败/);
  assert.match(el("pmWorkers").innerHTML, /901/);
  assert.equal(el("pmError").hidden, true);
  assert.match(fs.readFileSync(path.join(root, "static/pipeline-monitor.html"), "utf8"), /id="pmWorkerWindowLabel"/);
  console.log("monitor refresh: independent failures retain marked snapshots, fresh timestamps and recovery passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
