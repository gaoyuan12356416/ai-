const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

const assets = process.env.NAV_STATIC_DIR || path.join(__dirname, "../static");
const code = fs.readFileSync(path.join(assets, "quick-nav.js"), "utf8");
const config = JSON.parse(fs.readFileSync(path.join(assets, "navigation.json"), "utf8"));
const retired = ["ttAccountSettings", "ttPostPool", "ttAutoPublishTemplates", "ttAutoPublishRuns"];
const active = ["ttAccounts", "ttManualPublish", "ttPromotionChannels", "ttPromotionAuto"];

function withNewFeature() {
  const copy = JSON.parse(JSON.stringify(config));
  const group = copy.find(entry => entry.key === "tiktok_platform");
  group.items.push({ key: "futureTtPage", label: "New feature", module: "tt_posts", href: "/future-tt.html" });
  // A copied feature may reintroduce a link under a different group or key.
  copy.push({ key: "other", items: [
    { key: "viewAlias", view: "ttPostPool" },
    { key: "pathAlias", href: "https://ai.yingliangads.com/tt-auto-publish-template.html?id=42" },
    { key: "relativeAlias", href: "tt-publish-logs.html#today" },
    { key: "hashAlias", href: "/#ttAccountSettings" },
  ] });
  return copy;
}

async function renders(server, cached, user = { is_admin: true }) {
  const writes = [];
  const root = {
    classList: { add() {} }, querySelectorAll: () => [], querySelector: () => null,
    set innerHTML(value) { writes.push(value); },
  };
  const window = { location: new URL("https://ai.yingliangads.com/tt-post-pool.html") };
  const storage = {
    getItem: key => cached && key.startsWith("quickNavConfigCache")
      ? JSON.stringify({ items: cached, updatedAt: Date.now() }) : null,
    setItem() {}, removeItem() {},
  };
  vm.runInNewContext(code, {
    window, URL, localStorage: storage,
    document: { createElement: () => ({}), head: { appendChild() {} } },
    fetch: async () => ({ ok: !!server, json: async () => server }),
  });
  await window.QuickNav.render({ container: root, auth: { authenticated: true, user } });
  return writes.map(html => Array.from(html.matchAll(/data-quick-nav-key="([^"]+)"/g), match => match[1]));
}

test("retired links stay out of every render, including cached first paint and offline defaults", async () => {
  const stale = withNewFeature();
  for (const [server, cache] of [[stale, null], [stale, stale], [null, stale], [null, null]]) {
    const paints = await renders(server, cache);
    assert.equal(paints.length, 2);
    for (const keys of paints) {
      for (const key of [...retired, "viewAlias", "pathAlias", "relativeAlias", "hashAlias"]) {
        assert.ok(!keys.includes(key), key);
      }
      for (const key of active) assert.ok(keys.includes(key), key);
    }
    if (server || cache) assert.ok(paints[1].includes("futureTtPage"));
  }
});

test("permissions still govern active and newly added links", async () => {
  const [initial, final] = await renders(withNewFeature(), null, { permissions: { tt_promotion_auto: true } });
  for (const keys of [initial, final]) {
    assert.ok(keys.includes("ttPromotionAuto"));
    for (const key of ["ttPromotionChannels", "ttAccounts", "ttManualPublish", "futureTtPage", ...retired]) {
      assert.ok(!keys.includes(key), key);
    }
  }
});

test("legacy API permission records are still present", () => {
  const items = config.find(group => group.key === "tiktok_platform").items;
  for (const key of retired) {
    const item = items.find(i => i.key === key);
    assert.equal(item.module, "tt_posts");
    assert.equal(item.enabled, true);
  }
});


test("the shared shell also hides the four keys emitted by older scripts", () => {
  const css = fs.readFileSync(path.join(assets, "ui-topbar.css"), "utf8");
  const hiddenRules = Array.from(css.matchAll(/([^{}]+)\{\s*display:\s*none\s*!important;\s*\}/g), match => match[1]);
  for (const key of retired) {
    assert.ok(hiddenRules.some(rule => rule.includes(`.quick-nav-root [data-quick-nav-key="${key}"]`)), key);
  }
});
