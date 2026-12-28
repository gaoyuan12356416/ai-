// Run with Node + Playwright. All responses are local fixtures, including the static files.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const dir = path.resolve(__dirname, "../static");
const home = "https://ai.test/netshort-library.html";
const ID = "2151234567891234567";
const fixture = {
  shortPlayId: ID, shortPlayName:"夜色之后", name_cn:"夜色之后", language:"en_US",
  totalEpisode:68,free_chapter_count:8,status:1,publiced_at:"2026-11-30", shortPlayCover:"javascript:alert(1)",shortPlayLibraryRemark:"N003"
};
const mockStatus = {
  canLibrary:true,canReport:true,allReports:true,canLink:true,canManage:true,
  configured:true,channels:["CH-1"],environment:"test",catalog:{total:2,active:1,languages:["en_US","es_ES"]},
  sync:{catalog:{state:"succeeded",count:2,finishedAt:"2026-11-30T00:01:00Z"}}
};
async function run(browser) {
  const page = await browser.newPage({ viewport:{width:1370,height:900}, timezoneId:"Asia/Shanghai" });
  // In Beijing the new year has already started. NetShort still reports the previous UTC day.
  await page.clock.setFixedTime(new Date("2026-12-31T16:30:00Z"));
  page.setDefaultTimeout(4500);
  const errors=[], calls=[], links=[];
  page.on("pageerror",e=>errors.push(e));
  let status=mockStatus, isLogged=true;
  await page.route("**/*", async route=>{
    const req=route.request(), url=new URL(req.url()), p=url.pathname;
    const reply=data=>route.fulfill({json:data});
    if(url.origin!=="https://ai.test") return route.abort();
    if(p==="/api/ui/topbar") return reply({authenticated:isLogged,user:isLogged?{name:"测试用户",is_admin:status.allReports,permissions:{netshort_report:status.canReport,netshort_library:status.canLibrary}}:null});
    if(p==="/api/ui/navigation-layout") return reply({version:0,layout:null});
    if(p.startsWith("/api/netshort/")){
      const name=p.split("/").pop();
      const payload=req.postDataJSON();
      calls.push({name,payload,query:Object.fromEntries(url.searchParams)});
      if(name==="status") return reply(status);
      if(name==="catalog" && url.searchParams.get("output")==="ids")return reply({ids:[ID],total:1});
      if(name==="catalog") return reply({list:[links.length?{...fixture,myLinks:1}:fixture,{...fixture,shortPlayName:"<img src=x onerror=alert()>",status:0}],total:23});
      if(name==="effects"){
        const stats={paid:2,refunded:1,paidUsd:"65.50",afterFeeUsd:null,adUsd:"1.125"};
        return reply({list:[{story:"夜色之后",source:"fb",...stats}],total:1,summary:stats});
      }
      if(name==="info") return reply({shortPlayId:ID,shotIntroduce:"山谷中的故事"});
      if(name==="episodes") return reply({list:[{order:1,url:"https://cdn.test/1.mp4"},{order:2,url:"javascript:alert(1)"}]});
      if(name==="materials") return reply({list:[{materialType:"video",materialUrl:"https://cdn.test/v"}]});
      if(name==="links" && payload){
        links.push(payload);
        if(payload.linkType===2) return route.abort();
        return reply({...payload,linkId:ID,state:"succeeded",linkUrl:"https://ref.test/t"});
      }
      if(name==="link") return reply({...links.at(-1),state:"unknown"});
      if(name==="links") return reply({list:links.map(l=>({...l,linkId:ID,state:"succeeded",linkUrl:"https://ref.test/t"})),total:links.length});
      if(name==="orders") return reply({list:[{orderStatus:2,orderId:ID,orderAmount:null,afterFeeAmount:"0.00",clickId:"abc"}],total:1});
      if(name==="sync") return reply({accepted:true});
      if(["campaign","detail","summary"].includes(name)) return reply({list:[{date:"2026-11-30",linkId:ID,campaign:"<ads>",ad_revenue_dollars:"1.22"}],total:1});
      throw Error(name);
    }
    const file=path.join(dir,path.basename(p));
    return fs.existsSync(file)?route.fulfill({path:file}):route.fulfill({status:404});
  });
  const click=s=>page.click(s), text=s=>page.locator(s).innerText(), see=s=>page.getByText(s,{exact:true}).first().waitFor();
  const close=()=>click("dialog header button");
  const shots=async n=>{if(process.env.NS_SCREENSHOTS) await page.screenshot({path:path.join(process.env.NS_SCREENSHOTS,n+".png"),fullPage:true});};
  await page.goto(home); await see("ID "+ID);
  assert.equal(await page.locator("#rows img").count(),0);
  assert.equal(await page.locator("#rows tr:nth-child(2) [data-do=create]").isDisabled(),true);
  await shots("library");
  await click("[data-do=versions]");await see("编号 N003 ×");await see("1 / 2");
  assert.equal(calls.at(-1).query.code,"N003");
  await click("#sameCode");await see("1 / 2");
  await page.selectOption("#recent","24");await page.fill("#tag","Romance");
  await click("#filters .primary");await see("1 / 2");
  assert.equal(calls.at(-1).query.recent,"24");assert.equal(calls.at(-1).query.tag,"Romance");
  await click("#clear");await see("1 / 2");
  await click("#next"); await see("2 / 2");
  assert.equal(calls.at(-1).query.page,"2");
  await page.fill("#q","夜色"); await click("#filters .primary"); await see("1 / 2");
  assert.equal(calls.at(-1).query.q,"夜色");
  await click("[data-do=info]"); await see("山谷中的故事");
  assert(!calls.some(x=>x.name==="episodes"));
  await click("[data-story=episodes]"); await page.getByText("地址不可用").waitFor();
  assert.equal(await page.locator("#resources a").count(),1);
  await click("#checkAll");assert.equal(await page.locator("[data-pick]:checked").count(),1);
  await click("[data-preview]");assert.equal(await page.locator("#preview video").count(),1);
  await click("[data-story=materials]"); await see("视频 1");
  await Promise.all([page.waitForRequest(r=>r.url().includes("language=all")),page.selectOption("#sourceLang","all")]);
  await see("视频 1");
  assert.equal(calls.at(-1).query.language,"all");
  await click("dialog [data-do=create]");
  await page.fill("[name=customExt]","bad value");await click("#submitLink");
  assert.equal(links.length,0);
  await page.fill("[name=customExt]","test");await click("#submitLink");await see("推广长链");
  assert.equal(links.length,1);assert.equal(links[0].shortPlayId,ID);
  await close();await see("我的链接 (1)");await click("#rows [data-do=create]");await see("查看回执");
  assert.equal(calls.at(-1).query.mine,"1");assert.equal(links.length,1);
  await close(); await click("[data-view=links]"); await see("新建推广链接");
  await click("#action");await page.selectOption("#type","2");await click("#submitLink");await see("查询建链结果");
  await click("#lookup");await see("推广链接 · 待核对");
  assert.equal(links.length,2);assert(!("shortPlayId" in links[1]));assert(links[1].requestId!==links[0].requestId);
  await close();await click("[data-view=orders]");await see("0.00");
  const orderRange=calls.find(x=>x.name==="orders").query;
  assert.deepEqual([orderRange.start,orderRange.end],["2026-12-25","2026-12-31"]);
  assert.match(await text("#note"),/UTC\+0/);
  assert.equal(await text("#rows td:nth-child(4)"),"—");
  await click("[data-do=order]");await see("abc");await close();
  await page.fill("#start",""); await page.fill("#end",""); await click("#filters .primary"); await see("0.00");
  await click("#action");
  assert.equal(await page.inputValue("#range [name=start]"),"2026-12-25");
  assert.equal(await page.inputValue("#range [name=end]"),"2026-12-31");
  await page.fill("[name=start]","2026-01-01");await page.fill("[name=end]","2026-03-31");await click("#range .primary");
  assert.match(await text("#message"),/31/);
  await page.fill("[name=end]","2026-01-31");await click("#range .primary");await see("已提交同步任务。");
  assert.deepEqual(calls.find(x=>x.name==="sync").payload,{kind:"orders",start:"2026-01-01",end:"2026-01-31"});
  await click("[data-view=ads]");await see("1.22");
  assert.equal(await page.inputValue("#end"),"2026-12-31");
  assert.match(await text("#note"),/UTC\+0/);
  await page.clock.setFixedTime(new Date("2027-01-01T00:00:00Z"));
  await click("[data-kind=campaign]");await see("<ads>");
  assert.equal(await page.inputValue("#end"),"2027-01-01");
  await click("[data-kind=summary]");await see("1.22");
  await click("[data-view=effects]");await see("65.50");
  assert.equal(await text("#totals div:nth-child(4) strong"),"—");
  await page.locator("#dimensions select").nth(1).selectOption("source");await click("[data-days='0']");await see("fb");
  assert.equal(calls.at(-1).query.dims,"story,source");
  assert.equal(calls.at(-1).query.start,"2026-12-31");
  await shots("effects");
  await click("#coverage");assert.equal(await page.locator(".help code").count(),9);await close();
  await page.setViewportSize({width:390,height:844});
  status={...mockStatus,configured:false,environment:"unconfigured",channels:[]};
  await page.goto(home);await see("待配置");await see("ID "+ID);
  assert(await page.locator("#action").isDisabled());
  assert(await page.locator("[data-do=episodes]").first().isDisabled());
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await shots("mobile");
  status={...status,canLibrary:false,canLink:false,canManage:false,allReports:false,catalog:{}};
  await page.goto(home+"?role=report#reports");await see("0.00");
  assert(await page.locator("[data-view=catalog]").isHidden());
  assert(await page.locator("#action").isHidden());
  await click("[data-view=ads]");await see("1.22");
  assert(await page.locator("[data-kind=summary]").isHidden());
  isLogged=false;
  await page.goto(home); await page.reload(); await see("请先使用飞书登录。");
  assert(await page.locator("#workspace").isHidden());
  assert.deepEqual(errors,[]);
  console.log("NetShort UI: catalog, link safety, reports, permissions, empty configuration and mobile passed");
}
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROME_PATH||undefined,headless:true});
  try{await run(browser);}finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
