"use strict";
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const { chromium } = require(process.env.SOCIAL_ANALYTICS_PLAYWRIGHT_PACKAGE || "playwright");
const { fixtureOptions, report } = require("./test_social_analytics_ui_browser");
const assets = path.join(__dirname, "../static");
const url = "http://report.test/social-analytics.html";

async function check() {
  const browser = await chromium.launch({executablePath: process.env.SOCIAL_ANALYTICS_CHROMIUM_EXECUTABLE});
  try {
    const page = await browser.newPage({timezoneId: "America/Los_Angeles"});
    const queries = [], errors = [], exports = [];
    let optionsGate, reportGate, denyOptions = false;
    const optionRequests = [], checks = [];
    let version = "20261216T070500212466Z", count = 79;
    await page.clock.setFixedTime(new Date("2026-12-16T08:20:00Z"));
    await page.addInitScript(() => {
      const interval = window.setInterval.bind(window);
      window.setInterval = (fn, delay, ...args) => {
        if (delay === 60000) { window.checkVersion = fn; return 1; }
        return interval(fn, delay, ...args);
      };
    });
    const options = {...fixtureOptions, drama: Array.from({length: 6000},
      (_, i) => ({value: String(i), label: "示例剧目 " + i}))};
    page.on("pageerror", error => errors.push(error.message));
    await page.route("**/*", async route => {
      const request = route.request(), address = new URL(request.url());
      assert.equal(address.hostname, "report.test");
      assert.equal(request.method(), "GET");
      switch (address.pathname) {
        case "/api/ui/topbar": return route.fulfill({json: {authenticated: true}});
        case "/quick-nav.js": return route.fulfill({contentType: "text/javascript", body: "window.QuickNav={render(){}};"});
        case "/ui-topbar.js": return route.fulfill({contentType: "text/javascript", body: "window.UiTopbar={render(){},handleAuthAction(){}};"});
        case "/yt-landing-report.js": return route.fulfill({contentType: "text/javascript",
          body: "window.YTLandingReport={clear(){window.yt=null},load(q){window.yt=q.getAll('platform')}}"});
        case "/api/social-analytics/export.csv":
          exports.push(address.searchParams);
          return route.fulfill({contentType: "text/csv", body: "YouTube Shorts"});
        case "/api/social-analytics/options": {
          const fields = request.headers()["x-social-options"].split(",");
          optionRequests.push(fields);
          if (optionsGate) await optionsGate;
          const selected = Object.fromEntries(fields.map(key => [key, options[key]]));
          return route.fulfill(denyOptions ? {status: 403, json: {message: "没有权限"}} : {json: {scope: "tenant", options: selected}});
        }
        case "/api/social-analytics/refresh":
          checks.push(address.searchParams.get("after"));
          return route.fulfill({json: {state: "complete", version}});
        case "/api/social-analytics/report": {
          queries.push(address.searchParams);
          if (reportGate) await reportGate;
          const value = report(address.searchParams, "complete", true);
          Object.assign(value.meta, {warehouse_version: version, data_source: "ads_ai_hourly_warehouse",
            fetched_at: count === 79 ? "2026-12-16T07:15:47Z" : "2026-12-16T08:13:29Z"});
          if (address.searchParams.get("platform") === "x") {
            value.rows[0].published_count = value.totals.published_count = count;
          }
          return route.fulfill({json: value});
        }
      }
      const file = path.join(assets, path.basename(address.pathname));
      return fs.existsSync(file) ? route.fulfill({path: file}) : route.fulfill({status: 404, body: ""});
    });
    const loaded = () => page.locator("#report-content:not(.hidden)").waitFor();
    const reportRequest = () => page.waitForRequest(r => r.url().includes("/api/social-analytics/report?"));
    let releaseOptions, releaseReport;
    optionsGate = new Promise(resolve => { releaseOptions = resolve; });
    reportGate = new Promise(resolve => { releaseReport = resolve; });
    await page.goto(url + "?page=5");
    await page.waitForFunction(() => document.querySelector('#report-content').getAttribute('aria-busy') === 'true');
    const corrected = reportRequest();
    await page.locator("[data-range=yesterday]").click();
    await corrected;
    const yesterday = await page.locator("#date-end").inputValue();
    assert.equal(await page.locator("#date-start").inputValue(), yesterday);
    releaseReport();
    await loaded();
    assert.deepEqual(optionRequests, [["owner", "link_type", "language", "publish_template"]]);
    assert.equal(await page.locator('#dimension-filters input[name="platform"]').count(), 5);
    await page.locator('#report-body').getByText('YouTube Shorts', {exact:true}).waitFor();
    assert.equal(await page.locator('#dimension-filters input[name="drama"]').count(), 0);
    assert.equal(queries.at(-1).get("start"), yesterday);
    assert.equal(queries.at(-1).get("page"), "1");
    const tick = () => page.evaluate(() => window.checkVersion());
    await tick();
    assert.deepEqual(checks, [version], "Yesterday still follows verified updates");
    assert.match(await page.locator("#publication-window").textContent(), /12\/15 08:00 至 12\/16 08:00 前/);
    releaseOptions();
    const group = page.locator('[data-dimension="platform"]');
    await group.locator("summary").click();
    await group.locator('[value="x"]').check();
    assert.equal(await page.locator('input[name="drama"]').count(), 0);
    await page.locator("#apply-filters").click();
    await loaded();
    assert.deepEqual(queries.at(-1).getAll("platform"), ["x"]);
    await group.locator("summary").click();
    await group.locator('[value="x"]').uncheck();
    await group.locator('[value="youtube_shorts"]').check();
    await page.locator("#apply-filters").click();
    await loaded();
    assert.deepEqual(queries.at(-1).getAll("platform"), ["youtube_shorts"]);
    assert.equal(await page.locator('[data-metric="published_count"]').textContent(), "6");
    assert.deepEqual(await page.evaluate(() => window.yt), ["youtube"]);
    const download = page.waitForEvent("download");
    await page.locator("#export-report").click();
    await download;
    assert.deepEqual(exports.at(-1).getAll("platform"), ["youtube_shorts"]);
    await page.goto(url + "?platform=youtube&channel=channel-a&start=2026-10-19&end=2026-10-21&page=2&direction=asc&sort=clicks");
    await loaded();
    const saved = queries.at(-1);
    assert.equal(await page.evaluate(() => window.yt), null);
    assert.deepEqual(saved.getAll("channel"), ["youtube:channel-a"]);
    assert.deepEqual(["start","end","page","direction","sort"].map(k => saved.get(k)), ["2026-10-19","2026-10-21","2","asc","clicks"]);
    const drama = page.locator('[data-dimension="drama"]');
    await drama.locator("summary").click();
    await drama.locator(".option-search").fill("5999");
    await drama.locator('[value="5999"]').waitFor();
    assert.equal(await drama.locator(".filter-option:visible").count(), 1);
    await drama.locator('[value="5999"]').check();
    await drama.locator(".filter-clear").click();
    assert.equal(await drama.locator("input:checked").count(), 0);
    await page.goto(url);
    await loaded();
    assert.equal((Date.parse(queries.at(-1).get("end")) - Date.parse(queries.at(-1).get("start")))/86400000, 6);
    await page.goto(url + "?group_by=publish_template&publish_template=manual");
    await loaded();
    assert.deepEqual(queries.at(-1).getAll("publish_template"), ["manual"]);
    assert.equal(queries.at(-1).get("group_by"), "publish_template");
    await page.locator("#report-body").getByText("手动发布").first().waitFor();
    await page.goto(url + "?platform=x&start=2026-12-16&end=2026-12-16&group_by=date,platform&sort=published_count");
    await loaded();
    const note = page.locator("#publication-window");
    assert.match(await note.textContent(), /12\/16 08:00 起.*12\/16 15:05.*00:00/);
    assert.match(await page.locator("#report-updated").textContent(), /15:05 开始采集.*15:15 生成报表.*北京时间.*自动刷新/);
    assert.equal(await page.locator('[data-metric="published_count"]').textContent(), "79");
    const before = queries.length;
    await tick();
    assert.deepEqual(checks, [version,version]);
    assert.equal(queries.length, before, "Unchanged versions do not reload the report");
    version = "20261216T080500074593Z";
    count = 167;
    await group.locator("summary").click();
    await tick();
    assert.equal(checks.length, 2, "Wait for the filter to close");
    await group.locator("summary").click();
    await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await page.locator('#publication-window', {hasText: "16:05"}).waitFor();
    assert.equal(queries.length, before + 1);
    assert.equal(queries.at(-1).toString(), queries.at(-2).toString());
    assert.equal(await page.locator('[data-metric="published_count"]').textContent(), "167");
    await page.locator("#report-body").getByText("167", {exact: true}).waitFor();
    assert.match(await note.textContent(), /12\/16 16:05/);
    await page.locator("#report-search").fill("draft");
    await tick();
    assert.equal(checks.length, 3, "Do not refresh while editing");
    await page.goto(url + "?start=2026-12-12&end=2026-12-16");
    await loaded();
    await tick();
    assert.equal(checks.length, 4, "A range including today follows new versions");
    await page.goto(url + "?start=2026-12-12&end=2026-12-14");
    await loaded();
    await tick();
    assert.equal(checks.length, 4, "Historical ranges do not poll");
    const beforeDenial = queries.length;
    denyOptions = true;
    await page.goto(url + "?platform=x&owner=u2");
    await page.locator("#page-message.error").waitFor();
    assert.equal(await page.locator("[data-range=yesterday]").isDisabled(), true);
    assert.equal(await page.locator("#apply-filters").isDisabled(), true);
    assert.equal(await page.locator("#dimension-filters input").count(), 0);
    assert.equal(queries.length, beforeDenial);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({passed:true,initialFields:optionRequests[0],versionChecks:checks.length,fixtureDramas:6000}));
  } finally {
    await browser.close();
  }
}
check().catch(error => { console.error(error.stack); process.exitCode = 1; });
