// Exercise the real editor payload and save path with an isolated API stub.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const lane = "x-tag-auto";
const fields = new Map();
const field = id => {
  if (!fields.has(id)) fields.set(id, { value: "", checked: false });
  return fields.get(id);
};
const requests = [];
const ui = {
  pageIdFromQuery: () => "9", byId: field, initShell: () => {},
  setText: (node, value) => { node.textContent = value; }, showToast: () => {},
  API_BASE: "/api/admin/x-auto-posts",
  api: async (url, options) => { requests.push({ url, options }); return { item: { id: 9 } }; },
  readItem: result => result.item,
};
const context = {
  window: { XAutoPublish: ui, normalizeDramaLaunchWindow: value => Number(value), MaterialProductPicker: { read: () => ["Dramawave"] }, XEffectFields: { read: () => ({}) }, location: { href: "" } },
  document: { getElementById: field }, console, AbortController, setTimeout, clearTimeout,
};
context.location = context.window.location;
let source = fs.readFileSync(path.join(__dirname, "../static/" + lane + "-publish-template.js"), "utf8");
source = source.replace("  void ui.initShell({", "  window.testEditor = { state, buildPayload, saveTemplate };\n  void ui.initShell({");
vm.runInNewContext(source, context);
const editor = context.window.testEditor;
editor.state.selectedAccountIds.add("101");
editor.state.version = 6;
editor.state.templateReady = true;
editor.state.accountsLoaded = true;
Object.entries({
  templateName: "Duration regression", bodyTemplate: "{{drama_name}}\n{{desc}}",
  metricWindowDays: "1", dramaLaunchWindowDays: "0", cooldownDays: "0",
  materialDurationMin: "60", materialDurationMax: "", batchMaterialAccountLimit: "1", randomDailyCount: "2", randomStart: "00:00", randomEnd: "23:59", platform: "0",
  dramaSortBy: "spend", dramaSortDirection: "desc", materialSortBy: "spend", materialSortDirection: "desc",
}).forEach(([id, value]) => { field(id).value = value; });
field("scheduleModeRandom").checked = true;
assert.equal(editor.buildPayload().material_rule.duration_max_seconds, null);
assert.equal(editor.buildPayload().schedule.start, "00:00");
field("randomStart").value = "10:00"; field("randomEnd").value = "11:00";
assert.throws(() => editor.buildPayload(), /60/);
field("randomEnd").value = "11:01";
assert.equal(editor.buildPayload().schedule.end, "11:01");
field("randomStart").value = "00:00"; field("randomEnd").value = "23:59";
for (const value of ["601", "1800", "14400", "86400"]) {
  field("materialDurationMax").value = value;
  assert.equal(editor.buildPayload().material_rule.duration_max_seconds, Number(value));
}
for (const value of ["0", "-1", "1.5", "NaN", "59", "9007199254740992"]) {
  field("materialDurationMax").value = value;
  assert.throws(() => editor.buildPayload());
}
(async () => {
  field("materialDurationMax").value = "";
  await editor.saveTemplate({ preventDefault() {} });
  assert.equal(requests.length, 1);
  const saved = JSON.parse(requests[0].options.body);
  assert.equal(saved.material_rule.duration_min_seconds, 60);
  assert.equal(saved.material_rule.duration_max_seconds, null);
  assert.equal(saved.expected_version, 6);
  assert.equal(saved.schedule.start, "00:00");
  assert.equal(saved.schedule.end, "23:59");
  assert.equal(context.window.location.href, "/" + lane + "-publish-templates.html");
  console.log("PASS: blank, long, invalid bounds and editor save payload");
})().catch(error => { console.error(error); process.exitCode = 1; });
