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
let failed = "", count = 862, generated = "2026-12-02T06:34:00Z", staleCache = false, staleHeader = false, tick;
let now = Date.parse(generated);
let pendingView = "", releasePending;
class FixtureDate extends Date {
  constructor(...args) { super(...(args.length ? args : [now])); }
  static now() { return now; }
}
const common = () => ({ generated_at: generated, collected_at: "2026-12-02T01:51:00Z", scope: "all", allowed_channels: ["fb"], warnings: [] });
const context = {
  document, window: { addEventListener() {} }, location: { origin: "https://fixture.invalid" },
  URL, URLSearchParams, Date: FixtureDate, console, setTimeout, clearTimeout, setInterval(callback) { tick = callback; return 1; }, clearInterval() {},
  UiTopbar: { render() {} }, QuickNav: { render() {} },
  async fetch(url) {
    if (url === "/api/ui/topbar") return { ok: true, json: async () => ({ authenticated: true, user: { is_admin: true } }) };
    const view = new URL(url, "https://fixture.invalid").pathname.split("/").pop();
    if (view === pendingView) await new Promise(resolve => { releasePending = resolve; });
    if (view === failed) return { ok: false, status: 503, json: async () => ({ message: "监测服务暂不可用，保留上次数据" }) };
    let data = { ...common(), items: [], processes: [] };
    if (view === "summary") data = { ...common(), queue_state_version: 1,
      window: { start: "2026-12-01T16:00:00Z", end: generated },
      totals: { prepared: count, executing: 45, waiting: 29 },
      meta: { offload_cache_stale: staleCache },
      channels: [{ channel: "fb", stage: "prepare", completed: count, executing: 45, waiting: 29, throughput_per_hour: 22 }], sources: [] };
    if (view === "workers") data.items = [{ host_id: "cpu-main", last_seen_at: generated,
      root_disk_used_bytes: 2 ** 30, root_disk_total_bytes: 4 * 2 ** 30, root_disk_percent: 26,
      data_disk_used_bytes: 0, data_disk_total_bytes: 100 * 2 ** 30, data_disk_percent: 0,
      network_rx_bps: 12500000, network_tx_bps: 0,
      stages: [{ stage: "prepare", completed_today: count }] }];
    return { ok: true, headers: { get: name => name === "X-AI-Stale" && staleHeader ? "true" : null }, json: async () => data };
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
  assert.match(el("pmWorkers").innerHTML, /系统盘.*1 \/ 4 GiB · 26%/);
  assert.match(el("pmWorkers").innerHTML, /任务数据盘.*0 \/ 100 GiB · 0%/);
  assert.match(el("pmWorkers").innerHTML, /下行带宽<\/span><b>12.5 Mbps/);
  assert.match(el("pmWorkers").innerHTML, /上行带宽<\/span><b>0 Mbps/);
  assert.match(el("pmChannelRows").innerHTML, /data-column="executing">45/);
  failed = "summary"; count = 900; generated = "2026-12-02T06:40:00Z";
  await el("pmRefresh").onclick();
  assert.match(el("pmTotals").innerHTML, /862/);
  assert.match(el("pmWorkers").innerHTML, /900/);
  assert.match(el("pmWindowLabel").textContent, /数据已过期.*14:34:00/);
  assert.match(el("pmSummaryStale").textContent, /刷新失败.*最后成功更新：12\/02.*14:34:00/);
  assert.match(el("pmChannelRows").innerHTML, /data-column="executing">—/);
  assert.match(el("pmChannelRows").innerHTML, /data-column="throughput_per_hour">—/);
  assert.doesNotMatch(el("pmTotals").innerHTML, />45</);
  assert.match(el("pmTotals").innerHTML, /历史快照/);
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
  assert.equal(el("pmSummaryStale").hidden, true);
  // A successful HTTP response can still be the gateway's expired fallback.
  staleCache = true;
  await el("pmRefresh").onclick();
  assert.match(el("pmSummaryStale").textContent, /数据已过期.*旧缓存.*14:41:00/);
  assert.match(el("pmChannelRows").innerHTML, /data-column="executing">—/);
  assert.match(el("pmUpdated").textContent, /数据已过期.*14:41:00/);
  staleCache = false; staleHeader = true;
  await el("pmRefresh").onclick();
  assert.equal(el("pmSummaryStale").hidden, false);
  staleHeader = false;
  // Old generated_at is authoritative even if cache metadata says fresh.
  now = Date.parse(generated) + 61000;
  await el("pmRefresh").onclick();
  assert.match(el("pmSummaryStale").textContent, /超过 60 秒未更新/);
  assert.match(el("pmWorkers").innerHTML, /下行带宽<\/span><b>—/);
  generated = new Date(now).toISOString();
  await el("pmRefresh").onclick();
  assert.equal(el("pmSummaryStale").hidden, true);
  assert.match(el("pmChannelRows").innerHTML, /data-column="executing">45/);
  // Expire an open page independently of a response or refresh success.
  document.hidden = true; now += 61000; tick();
  assert.match(el("pmChannelRows").innerHTML, /data-column="executing">—/);
  assert.match(el("pmSummaryStale").textContent, /数据已过期/);
  // A blocked details request must not postpone the summary failure warning.
  document.hidden = false; generated = new Date(now).toISOString();
  pendingView = "tasks"; failed = "summary";
  const pending = el("pmRefresh").onclick();
  await new Promise(setImmediate);
  assert.match(el("pmSummaryStale").textContent, /刷新失败/);
  assert.match(el("pmChannelRows").innerHTML, /data-column="executing">—/);
  pendingView = ""; releasePending(); await pending;
  assert.match(fs.readFileSync(path.join(root, "static/pipeline-monitor.html"), "utf8"), /id="pmWorkerWindowLabel"/);
  console.log("monitor refresh: HTTP failure, stale 200, stale header, snapshot age, idle-page expiry, independent warning and recovery passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
