// Run build.py ui, then playwright-cli run-code --filename=.../check_social_filters.js
// from the directory containing ui/. Only built assets and synthetic data are used.
async page => {
  const base = 'https://report.test/';
  const url = base + 'social-analytics.html';
  const checks = [], errors = [], reports = [];
  const check = (ok, name) => {
    if (!ok) throw new Error(name + ' ' + errors.join(', '));
    checks.push(name);
  };
  const options = {
    platform:['Facebook','TikTok','X','YouTube'].map(label => ({label,value:label.toLowerCase()})),
    drama:Array.from({length:6000}, (_,i) => ({value:String(200000+i),label:'测试剧目 ' + i})),
    channel:Array.from({length:4800}, (_,i) => ({value:'youtube:account-' + i,label:'账号 ' + i})),
    owner:[{value:'user',label:'测试人员'}],language:[{value:'en',label:'English'}],
    link_type:[{value:'auto',label:'自动发布'}],publish_template:[{value:'manual',label:'手动发布'}]
  };
  let release, pending = new Promise(resolve => { release = resolve; });
  const requests = [], common = 'owner,link_type,language,publish_template';
  let slowReport, finishReport, rejectReport = false;
  let failure = 0;
  const onError = e => errors.push(e.message);
  page.on('pageerror',onError);
  page.setDefaultTimeout(6000);
  const routeHandler = async route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    const ok = json => route.fulfill({json});
    if (request.method() !== 'GET' || !request.url().startsWith(base)) return route.abort();
    if (path === '/api/ui/topbar') return ok({authenticated:true,user:{name:'测试',role:'admin'},modules:[]});
    if (path === '/api/social-analytics/options') {
      const fields = request.headers()['x-social-options'];
      requests.push(fields);
      await pending;
      return failure ? route.fulfill({status:failure,json:{message:'测试错误'}}) :
        ok({options:Object.fromEntries(fields.split(',').map(key=>[key,options[key]]))});
    }
    if (path === '/api/social-analytics/report') {
      const query = new URL(request.url()).searchParams;
      reports.push(query);
      if (slowReport) await slowReport;
      if (rejectReport) return route.fulfill({status:403,json:{message:'无权限'}});
      return ok({meta:{start:query.get('start'),end:query.get('end')},totals:{},rows:[],ranking:[],trend:[],
        pagination:{page:1,pages:1,total:0,page_size:50},quality:{complete:true},group_by:query.get('group_by').split(',')});
    }
    if (path === '/navigation.json') return ok([]);
    if (path.startsWith('/api/')) return ok({});
    if (/^\/[a-z-]+\.(js|css|html)$/.test(path)) return route.fulfill({path:'ui'+path});
    return route.abort();
  };
  await page.route('**/*',routeHandler);
  const filter = key => page.locator('[data-dimension="'+key+'"]');
  const open = async key => {
    const group = filter(key);
    await group.locator('summary').click();
    return group;
  };
  const search = (key,term) => filter(key).locator('.option-search').fill(term);
  const checked = (key, value) => filter(key).locator('input[value="'+value+'"]');
  const ready = () => page.locator('#report-content:not(.hidden)').waitFor();
  const goto = async (query='') => { await page.goto(url+query); await ready(); };
  const apply = async () => { await page.locator('#apply-filters').click(); await ready(); };
  try {
    await goto();
    check(requests.join()===common && await filter('platform').locator('.filter-option').count()===4,'渠道在点击前已就绪，仅并行取小列表');
    const platform = await open('platform');
    check((await platform.locator('.filter-option').allTextContents()).join() === 'Facebook,TikTok,X,YouTube','四个固定渠道');
    await checked('platform','youtube').check();
    await apply();
    check(requests.length===1 && reports.at(-1).get('platform')==='youtube','只选渠道不新增筛选请求');
    await goto('?platform=x&platform=facebook');
    check(requests.length===2 && requests.every(r=>r===common) && reports.at(-1).getAll('platform').length===2,'渠道链接不等待全量选项');
    const drama = await open('drama');
    await drama.getByText(/输入剧名或剧目 ID 搜索/).waitFor();
    check(requests.length===2 && !await drama.locator('input:checked,.filter-option').count(),'剧目空搜索不请求、不铺开');
    const waiting = page.waitForRequest(r=>r.url().endsWith('/social-analytics/options'));
    await search('drama','测试剧目');
    await waiting;
    await open('owner');
    await open('platform');
    await checked('platform','tiktok').check();
    check(requests.length===3 && requests.at(-1)==='drama' && await checked('platform','x').isChecked(),'其他请求阻塞时仍可选择渠道');
    await open('drama');
    await search('drama','205999');
    release();
    await checked('drama','205999').check();
    check(await drama.locator('.filter-option').count()===1 && requests.length===3,'共用一个请求并使用最后的剧目 ID');
    await search('drama','测试剧目 1000');
    await checked('drama','201000').check();
    await search('drama','不存在');
    check(await drama.locator('.filter-empty').textContent()==='没有匹配选项','搜索空结果');
    await search('drama','');
    check(await drama.locator('input:checked').count()===2,'不同关键词下勾选的剧目都保留');
    await search('drama','测试剧目');
    check(await drama.locator('.filter-option').count()===50,'6000 个剧目只渲染前 50 项');
    await drama.locator('[data-more]').click();
    check(await drama.locator('.filter-option').count()===100 && await drama.locator('.option-search').isVisible(),'继续展示且不关闭菜单');
    const channel = await open('channel');
    await channel.locator('[data-more]').waitFor();
    check(await channel.locator('.filter-option').count()===50,'4800 个账号只渲染一页');
    await search('channel','account-4799');
    await checked('channel','youtube:account-4799').check();
    for (const key of ['owner','link_type','language','publish_template']) {
      await open(key); await checked(key,options[key][0].value).check();
    }
    await apply();
    const last = reports.at(-1);
    check(requests.length===4 && requests.at(-1)==='channel' && last.getAll('drama').sort().join()==='201000,205999' &&
      last.get('channel')==='youtube:account-4799' && Object.keys(options).every(k=>last.has(k)),'七项组合筛选及跨页提交');
    await page.reload(); await ready();
    await open('drama');
    await drama.locator('input:checked').first().waitFor();
    check(await drama.locator('input:checked').count()===2 && reports.at(-1).get('channel')==='youtube:account-4799','重新打开链接恢复多选');
    await drama.locator('.filter-clear').click();
    await apply();
    check(!reports.at(-1).has('drama') && reports.at(-1).has('channel'),'按维度清除');
    await page.locator('#reset-filters').click(); await apply();
    check(!Object.keys(options).some(key=>reports.at(-1).has(key)),'重置清除全部选择');
    await goto('?platform=youtube&channel=account-4799');
    check(reports.at(-1).get('channel')==='youtube:account-4799','旧频道链接兼容');
    failure=503;
    await goto();
    await open('owner');
    await filter('owner').getByText(/加载失败/).waitFor();
    await open('platform'); await checked('platform','x').check();
    failure=0; await open('owner'); await checked('owner','user').check(); await apply();
    check(reports.at(-1).get('owner')==='user' && reports.at(-1).get('platform')==='x','接口失败后可重试且不影响渠道');
    pending = new Promise(resolve => { release = resolve; });
    slowReport = new Promise(resolve => { finishReport = resolve; });
    await page.goto(url);
    await open('owner');
    check(await page.locator('#apply-filters').isDisabled(),'报表和选项都未鉴权前不能操作');
    release();
    await checked('owner','user').check();
    await open('platform'); await checked('platform','youtube').check();
    check(await page.locator('#apply-filters').isEnabled(),'首屏报表未完成时，已授权的筛选项可用');
    finishReport(); slowReport = null;
    await apply();
    check(reports.at(-1).get('owner')==='user' && reports.at(-1).get('platform')==='youtube','慢查询不能覆盖用户已修改的条件');
    rejectReport=true;
    await page.goto(url); await page.locator('#page-message.error').waitFor();
    check(!await page.locator('#dimension-filters input').count() && await page.locator('#apply-filters').isDisabled(),'报表拒绝后清除已预取选项');
    rejectReport=false;
    failure=403;
    const count = reports.length;
    await page.goto(url+'?owner=user');
    await page.locator('#page-message.error').waitFor();
    check(count===reports.length && !await page.locator('#dimension-filters input').count() &&
          await page.locator('#apply-filters').isDisabled(),'权限拒绝不展示选项、不查报表');
    check(!errors.length,'无脚本异常');
    return checks;
  } finally {
    release(); finishReport?.();
    await page.goto('about:blank');
    await page.unroute('**/*',routeHandler);
    page.off('pageerror',onError);
  }
}
