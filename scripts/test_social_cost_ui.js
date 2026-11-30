"use strict";
// Isolated fixture: no production session or external request is used.
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const {chromium} = require(process.env.SOCIAL_ANALYTICS_PLAYWRIGHT_PACKAGE || 'playwright');
const {report} = require('./test_social_analytics_ui_browser');
async function main() {
  const browser = await chromium.launch({executablePath:process.env.SOCIAL_ANALYTICS_CHROMIUM_EXECUTABLE});
  try {
    const page = await browser.newPage({viewport:{width:1500,height:1000}}), errors = [], queries = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', async route => {
      const u = new URL(route.request().url());
      assert.equal(u.hostname, 'report.test'); assert.equal(route.request().method(), 'GET');
      if (u.pathname === '/api/ui/topbar') return route.fulfill({json:{authenticated:true}});
      if (u.pathname === '/quick-nav.js') return route.fulfill({body:'window.QuickNav={render(){}};',contentType:'text/javascript'});
      if (u.pathname === '/ui-topbar.js') return route.fulfill({body:'window.UiTopbar={render(){},handleAuthAction(){}};',contentType:'text/javascript'});
      if (u.pathname === '/api/social-analytics/report') {
        queries.push(u.searchParams);
        const value = report(u.searchParams,'complete');
        value.rows.forEach((r,i) => Object.assign(r, {cost_per_publish:i === 0 ? .2321 : null,
          revenue_per_publish:i === 0 ? 3.4567 : null, cost_status_label:i === 0 ? '估算·有缺项' : '无法估算',
          cost_note:'接口费 $0.2000，流量费 $0.0321；缺项未按零费用确认。'}));
        return route.fulfill({json:value});
      }
      const file=path.join(__dirname,'../static',path.basename(u.pathname));
      return fs.existsSync(file) ? route.fulfill({path:file}) : route.fulfill({status:404,body:''});
    });
    await page.goto('http://report.test/social-analytics.html');
    await page.locator('#report-content:not(.hidden)').waitFor();
    const heads=await page.locator('#report-head th').allTextContents();
    assert.match(heads.at(-2), /单次发布成本/); assert.match(heads.at(-1), /单次发布收入/);
    const first=page.locator('#report-body tr').first();
    assert.match(await first.locator('td').nth(-2).textContent(), /\$0\.2321.*估算·有缺项/);
    assert.equal(await first.locator('td').nth(-1).textContent(), '$3.4567');
    assert.match(await first.locator('td').nth(-2).getAttribute('title'), /接口费.*流量费/);
    assert.match(await page.locator('#unit-metric-note').textContent(), /含历史帖子收入/);
    const response=page.waitForResponse(r=>r.url().includes('sort=cost_per_publish'));
    await page.locator('[data-sort=cost_per_publish]').click(); await response;
    assert.equal(queries.at(-1).get('sort'), 'cost_per_publish');
    await page.locator('#report-content[aria-busy=false]').waitFor();
    await page.locator('.analytics-table-scroll').evaluate(e=>e.scrollLeft=e.scrollWidth);
    const output=path.join(__dirname,'../output/playwright/social-cost');fs.mkdirSync(output,{recursive:true});
    await page.locator('.detail-panel').screenshot({path:path.join(output,'unit-cost.png')});
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({passed:true, checks:8, screenshot:path.join(output,'unit-cost.png')}));
  } finally { await browser.close(); }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
