'use strict';
// Isolated browser fixtures; all network requests are intercepted.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.env.SOCIAL_ANALYTICS_PLAYWRIGHT_PACKAGE || 'playwright');
const {report} = require('./test_social_analytics_ui_browser');
async function main() {
  const browser = await chromium.launch({executablePath:process.env.SOCIAL_ANALYTICS_CHROMIUM_EXECUTABLE});
  const errors = [], requests = [];
  try {
    const page = await browser.newPage({viewport:{width:1440,height:1000}});
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      assert.equal(url.hostname,'report.test'); assert.equal(route.request().method(),'GET');
      if (url.pathname === '/api/ui/topbar') return route.fulfill({json:{authenticated:true}});
      if (url.pathname === '/quick-nav.js') return route.fulfill({body:'window.QuickNav={render(){}};',contentType:'text/javascript'});
      if (url.pathname === '/ui-topbar.js') return route.fulfill({body:'window.UiTopbar={render(){},handleAuthAction(){}};',contentType:'text/javascript'});
      if (url.pathname === '/api/social-analytics/report') {
        requests.push(url.searchParams);
        const value = report(url.searchParams,'complete');
        if (value.group_by.includes('publish_template')) value.template_timeline = {
          dates:['2026-11-24','2026-11-25','2026-11-26'], warnings:[],
          rows:[
            {platform:'facebook',template:'facebook:1',label:'Facebook #1 剧目模板 <script>bad()</script>',current_state:'enabled',history_status:'available',enabled_hours:60,counts:[2,0,3],period_metrics:{revenue:33.33,revenue_per_publish:6.666,data_status:'complete'},daily_metrics:[{revenue:10.01,revenue_per_publish:5.005,data_status:'complete'},{revenue:3.33,revenue_per_publish:null,data_status:'complete'},{revenue:19.99,revenue_per_publish:6.6633,data_status:'partial',iaa_pending:true}],intervals:[
              {start:'2026-11-24T00:00:00Z',end:'2026-11-25T12:00:00Z',state:'enabled'},
              {start:'2026-11-25T12:00:00Z',end:'2026-11-26T00:00:00Z',state:'disabled'},
              {start:'2026-11-26T00:00:00Z',end:'2026-11-27T00:00:00Z',state:'enabled'}]},
            {platform:'x',template:'x:2',label:'X #2 零发布模板',current_state:'disabled',counts:[0,0,0],enabled_hours:0,intervals:[{start:'2026-11-24',end:'2026-11-27',state:'disabled'}]},
            {platform:'x',template:'x:3',label:'X #3 历史缺失',current_state:'unknown',counts:[null,1,0],counts_partial:true,intervals:[]},
            {platform:'youtube',template:'youtube_global_pool',label:'YouTube 全局素材池',current_state:'not_applicable',enabled_hours:0,counts:[2,0,1],intervals:[],
              period_metrics:{revenue:12.6,revenue_per_publish:4.2},daily_metrics:[{revenue:10,revenue_per_publish:5},{revenue:0.6,revenue_per_publish:null},{revenue:2,revenue_per_publish:2}]}
          ]};
        return route.fulfill({json:value});
      }
      const file=path.join(__dirname,'../static',path.basename(url.pathname));
      return fs.existsSync(file) ? route.fulfill({path:file}) : route.fulfill({status:404,body:''});
    });
    await page.goto('http://report.test/social-analytics.html?start=2026-11-24&end=2026-11-26&group_by=publish_template');
    await page.locator('#template-gantt tbody tr').first().waitFor();
    assert.equal(await page.locator('#template-gantt tbody tr').count(),4);
    assert.equal(await page.locator('#template-gantt tbody tr').first().locator('.gantt-count').nth(1).textContent(),'0 帖');
    assert.equal(await page.locator('.gantt-period-income').first().textContent(),'$33.33');
    assert.equal(await page.locator('.gantt-period-per-post').first().textContent(),'$6.6660');
    assert.equal(await page.locator('.gantt-income').nth(1).textContent(),'收入 $3.33');
    assert.equal(await page.locator('.gantt-per-post').nth(1).textContent(),'每帖 —');
    assert.equal(await page.locator('.gantt-income').nth(2).textContent(),'收入 $19.99*');
    assert.equal(await page.locator('#template-gantt script').count(),0,'Labels must be escaped');
    await page.locator('#template-gantt tbody tr').first().locator('.gantt-cell').nth(1).click();
    assert.match(await page.locator('#template-gantt-detail').textContent(),/00:00–12:00 开启；12:00–24:00 关闭/);
    assert.match(await page.locator('#template-gantt-detail').textContent(),/收入 \$3.33 · 每帖收入 —/);
    assert.match(await page.locator('#template-gantt-note').textContent(),/同期收入/,'Definition stays visible after selecting a cell');
    assert.equal(await page.locator('#template-gantt tbody tr').nth(2).locator('.gantt-count').first().textContent(),'— 帖');
    await page.locator('#gantt-hide-zero').check();
    assert.equal(await page.locator('#template-gantt tbody tr').count(),3);
    const pool = page.locator('#template-gantt tbody tr').filter({hasText:'YouTube 全局素材池'});
    assert.equal(await pool.locator('.gantt-period-count').textContent(),'3');
    assert.equal(await pool.locator('.gantt-period-income').textContent(),'$12.60');
    assert.equal(await pool.locator('.gantt-period-per-post').textContent(),'$4.2000');
    assert.doesNotMatch(await pool.textContent(),/开启 0 小时/);
    await pool.locator('.gantt-cell').nth(1).click();
    assert.match(await page.locator('#template-gantt-detail').textContent(),/收入 \$0.60 · 每帖收入 —.*未记录素材池启停时段/);
    const requestCount=requests.length;
    await page.locator('#gantt-hide-zero').uncheck();
    assert.equal(requests.length,requestCount,'Local chart toggle should not re-query');
    const output = process.env.SOCIAL_GANTT_SCREENSHOT;
    if (output) await page.locator('#template-gantt').screenshot({path:output});
    await page.setViewportSize({width:390,height:844});
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth+1),'Mobile page must not overflow');
    await page.locator('[name="group"][value="publish_template"]').uncheck();
    await page.locator('[name="group"][value="platform"]').check();
    await page.locator('#apply-filters').click();
    await page.waitForFunction(() => document.querySelector('#template-gantt').hidden);
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({status:'PASS',checks:24,mutations:0}));
  } finally { await browser.close(); }
}
main().catch(error => {console.error(error.stack);process.exitCode=1;});
