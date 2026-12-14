// Run with playwright-cli run-code --filename=ops/ai-workbench/browser_checks.js.
// Serve the output of build.py with python -m http.server 17963 --bind 127.0.0.1.
// Every API response is synthetic and non-local requests are blocked.
async page => {
  const base = "http://127.0.0.1:17963/";
  const errors = [], writes = [], reads = [], checked = [];
  const assert = (ok, message) => {
    if (!ok) throw new Error("FAIL " + message);
    checked.push(message);
  };
  const delay = () => {
    let release;
    const promise = new Promise(resolve=>release=resolve);
    return {promise,release};
  };
  const user = {user_id:"demo", tenant_key:"demo", name:"本地测试", is_admin:true, permissions:{}};
  const fb = {id:14,name:"本地模板",status:"enabled",version:2,current_version:2,
    config:{group_ids:[11,22],material_products:["Dramawave"],message_template:"示例文案",max_pages_per_material:1,
      video_template:"original",schedule:{mode:"random",daily_count:1,start:"10:00",end:"22:00"}},
    target_daily_plans:[{local_date:"2026-12-14",targets:[{target_id:"1234567890",times:["11:32"]}]}]};
  const tt = {id:27,enabled:true,version:4,name:"测试频道",config:{account_ids:[13],model:"rules",
    video_template:"random_overlay",ai_copy:false,caption_template:"示例 {desc}",schedule:{mode:"fixed",times:["11:00"]}}};
  let groups = [11], save, workers, version = 1, fail = 0, deny = 0, manual = 0;
  page.setDefaultTimeout(5000);
  page.on("pageerror",e=>errors.push(e.message));
  const promptsBeforeLeaving = () => page.evaluate(() => {
    const event=new Event("beforeunload", {cancelable:true});
    window.dispatchEvent(event);
    return event.defaultPrevented;
  });
  let fbRetry=false;
  const routeHandler = async route => {
    const r = route.request(), url = new URL(r.url()), p = url.pathname;
    const ok = json=>route.fulfill({json});
    if (!r.url().startsWith(base)) return route.abort();
    if (r.method()!=="GET") {
      const body = r.postDataJSON();
      writes.push({p,body});
      if (p.endsWith("/run-now")) {
        if (++manual===1) return route.abort("connectionreset");
        return ok({ok:true,operation_id:body.operation_id,due_slot_id:234});
      }
      if (save) await save.promise;
      if (fbRetry && p.endsWith("/templates/14")) return ok({item:{...fb,version:3}});
      return route.fulfill({status:400,json:{message:"本地拦截"}});
    }
    if (p==="/navigation.json") return ok([]);
    if (!p.startsWith("/api/")) return route.continue();
    reads.push(p+url.search);
    if (p.endsWith("/topbar") || p.endsWith("/auth/me")) return ok({authenticated:true,user,enabled:true,modules:[]});
    if (p.endsWith("/templates/14")) return ok({item:fb});
    if (p.endsWith("/groups")) return ok({items:groups.map(group_id=>({group_id,name:"演示",publishable_pages:5,total_pages:6})),summary:{total_groups:2}});
    if (p.endsWith("/tt-promotion/channels")) return ok({items:[{account_id:13,nickname:"测试频道",eligible:true,language:"en",followers:171}]});
    if (p.endsWith("/templates")) return ok({items:[p.includes("tt-promotion")?tt:fb],total:1});
    if (p.endsWith("/bootstrap")) return ok({settings:{},enabled:true,source:{},can_manage_settings:true,channels_loaded:true,channels:[]});
    if (deny && (p.includes("pipeline-monitor") || p.includes("ai-workbench"))) return route.fulfill({status:deny,body:"denied"});
    if (p.endsWith("/pipeline-monitor/tasks")) {
      if (fail) return route.fulfill({status:fail,json:{message:"临时不可用"}});
      return ok({total:1,items:[{id:1,stage:"publish",channel:"fb",status:url.searchParams.get("status")||"published",source_id:"TESTROW"}]});
    }
    if (p.endsWith("/workers")) {
      if (workers) await workers.promise;
      const seen = new Date().toISOString();
      return ok({items:[
        {host_id:"cpu-main",last_seen_at:seen,network_rx_bps:38100000,network_tx_bps:0,data_disk_total_bytes:2**30},
        {host_id:"hk-gpu",last_seen_at:seen,gpu_count:1,network_rx_bps:30400,network_tx_bps:201000000},
        {host_id:"hk-gpu-02",last_seen_at:seen,stale:true,network_rx_bps:50000000},
        {host_id:"fixture",last_seen_at:seen,network_tx_bps:12500000}
      ],processes:[],capacity:{version,hosts:[{host_id:"fixture",stage:"prepare",ceiling:4,max_workers:4}],
        global_publish_limit:7,channel_limits:{x:2,fb:3,tt:4,youtube:4}}});
    }
    if (p.endsWith("/social-analytics/report")) return ok({
      meta:{start:"2026-12-02",end:"2026-12-04"},summary:{},totals:{revenue:6},data:[],rows:[],
      ranking:[],trend:[],items:[],pagination:{page:1,pages:1,total:0,page_size:50},quality:{complete:true},group_by:["date","platform"]});
    if (p.endsWith("/fb-auto-publish/runs")) {
      const run = {id:534,template_id:3,name:"演示",template_version:2,status:"completed",
        display_status:"attention_required",display_status_label:"待处理",display_reason:"有回执待确认",
        trigger_type:"auto",task_counts:{total:1,published:0,review:1,pending:0,active:0,failed:0,skipped:0}};
      const task = {id:85,page_id:"1000",name:run.name,status:"submitted",unknown_outcome:1,
        template_id:3,run_id:run.id,template_version:2};
      const params = url.searchParams, mode=params.get("view");
      if (mode==="info") return ok({ok:true,title:"本地文案",total:1,page:1,pages:1,items:[{result_kind:"unknown"}]});
      return ok({ok:true,templates:[{id:3,name:"演示"}],pages:2,page:Number(params.get("page")||1),total:52,
        stats:{active:0,completed:0,attention:52},run,items:[mode==="batches" ? run : task]});
    }
    const now = new Date().toISOString();
    if (p.endsWith("/ai-workbench/summary")) return ok({checked:now,weekStart:"2026-12-07",weekEnd:"2026-12-13",
      fb:{week:{review:3,unknown:1,checking:2,reviewByTemplate:{"3":3}},samples:{}}});
    if (p.endsWith("/pipeline-monitor/summary")) return ok({generated_at:now,channels:[],scope:"all",allowed_channels:["fb","tt"],totals:{},sources:[],warnings:[]});
    return ok({ok:true,items:[],accounts:[],total:0,holds:[],page:1,summary:{},settings:{},enabled:true});
  };
  await page.route("**/*",routeHandler);
  const loc = q=>page.locator(q).first();
  const go = name=>page.goto(base+name);
  const visible = q=>loc(q).waitFor({state:"visible"});
  const waitText = (q,text)=>page.locator(q).filter({hasText:text}).first().waitFor({state:"visible"});
  try {
    await go("fb-auto-publish-templates.html");
    for (let i=0;i<3;i++) {
      if (i) await page.reload();
      await loc("[data-action=run]").click();
      await loc("#confirmAccept").click();
      await waitText("#planReceipt",i===0?"待确认":"234");
      await visible("[data-action=run]:enabled");
    }
    assert(writes.length===3 && writes[0].body.operation_id===writes[1].body.operation_id &&
      writes[1].body.operation_id!==writes[2].body.operation_id,"回执丢失后复用原编号，新计划另取编号");

    await go("fb-auto-publish-template.html?id=14");
    await visible("#poolNotice");
    assert(await loc("#saveTemplate").isDisabled(),"原池缺失时不会静默保存");
    groups=[11,22];
    await loc("#retryPools").click();
    await visible("#saveTemplate:enabled");
    assert(await page.locator("#poolList :checked").count()===2,"重读后保留已选池");
    await loc("#targetDayPlan summary").click();
    const search=loc("#targetPlanSearch0");
    await search.fill("123"); await search.press("Enter");
    assert(writes.length===3 && await search.evaluate(e=>!e.form),"Page 查询独立于保存表单");
    assert(!await promptsBeforeLeaving(),"只查询 Page 不触发离开确认");
    await loc("#name").fill("测试编辑");
    save=delay();
    const fbRequest=page.waitForRequest(r=>r.method()==="POST");
    await loc("#saveTemplate").click();
    await fbRequest;
    await visible("#editorContent[inert]");
    assert(writes.length===4 && writes[3].body.expected_version===2 && writes[3].body.group_ids.length===2,"FB 提交冻结并保留版本与选择");
    save.release();
    await visible("#saveTemplate:enabled");
    assert(await promptsBeforeLeaving(),"保存未成功仍提示存在未保存配置");
    fbRetry=true;
    await loc("#saveTemplate").click();
    await page.waitForURL("**/fb-auto-publish-templates.html");
    await go("tt-promotion-auto.html");
    await loc("button[data-act=edit]").click();
    const input=loc("#edit-template input[data-search]");
    await input.fill("测试"); await input.press("Enter");
    assert(writes.length===5 && !await promptsBeforeLeaving() && await input.evaluate(e=>!e.form),"TT 查询独立于保存表单");
    save=delay();
    const request=page.waitForRequest(r=>r.method()==="POST");
    await loc("#edit-template button[type=submit]").click();
    await request;
    assert(writes.length===6 && writes[5].body.expected_version===4 && await input.evaluate(e=>!!e.closest("[inert]")),"TT 提交冻结并保留版本");
    save.release();
    await visible("#edit-template button[type=submit]:enabled");

    await go("pipeline-monitor.html");
    await visible("#pmCap0"); await waitText("#pmTaskRows","TESTROW");
    const network = id => page.locator('[data-worker-host="'+id+'"] .pm-resource-head').filter({hasText:/[上下]行带宽/});
    const rates = id => network(id).locator("b").allTextContents();
    assert((await rates("cpu-main")).join() === "19.1%,0%", "带宽按 200 Mbps 换算，保留实际零值");
    assert((await network("cpu-main").first().locator("..").getAttribute("title")).includes("38.1 Mbps / 公网上限 200 Mbps"), "悬停显示网卡速率和公网上限");
    assert((await rates("hk-gpu")).join() === "<0.1%,100.5%", "低速非零和超出参考上限的网卡读数");
    const bars = network("hk-gpu").locator("..").locator(".pm-meter > span");
    const bounds = await bars.evaluateAll(nodes => nodes.map(n => n.getBoundingClientRect().top));
    assert(bounds.length===2 && bounds[0]===bounds[1] && await bars.last().evaluate(n=>n.style.width==="100%"), "两条 GPU 带宽进度条同行且宽度不越界");
    assert((await rates("hk-gpu-02")).join() === "—,—" && (await rates("fixture")).join() === "—,12.5 Mbps", "过期不显示比率，未知上限保留网卡速率");
    await loc("#pmCap0").fill("9"); await loc("h1").click();
    await loc("#pmChannel").selectOption("fb"); await loc("#pmStage").selectOption("prepare");
    fail=503;
    await page.getByText("查看今日全部待核对任务",{exact:true}).click();
    await waitText("#pmTaskCount","读取失败");
    assert(!await loc("#pmTaskRows").innerText() && !await loc("#pmStage").inputValue() && !await loc("#pmChannel").inputValue(),"切换条件失败时清除旧任务及范围");
    assert(await loc("#pmCap0").inputValue()==="9","失焦刷新保留容量修改");
    fail=0;
    workers=delay();
    const incoming=page.waitForRequest(r=>r.url().includes("/workers?"));
    await loc("#pmRefresh").click(); await incoming;
    await loc("#pmStatus").selectOption("failed");
    await waitText("#pmTaskRows","原状态 failed");
    assert(reads.some(q=>q.includes("status=failed")),"服务器刷新不阻塞任务请求");
    version=2; workers.release(); workers=null;
    await waitText("#pmCapacityForms","版本已变更");
    assert(await loc("#pmCap0").inputValue()==="9" && await loc(".pm-capacity-row button[type=submit]").isDisabled(),"版本冲突不能覆盖草稿或新配置");
    await loc("[data-draft] button").click();
    assert(await loc("#pmCap0").inputValue()==="4","明确丢弃后加载当前配置");
    fail=503; await loc("#pmRefresh").click();
    await waitText("#pmTaskCount","刷新失败");
    assert((await loc("#pmTaskRows").innerText()).includes("TESTROW"),"同条件失败标明旧快照");
    deny=403; await loc("#pmRefresh").click();
    await waitText("#pmTaskCount","无权查看");
    await loc("#pmCap0").waitFor({state:"detached"});
    const before=reads.length;
    await loc("#pmRefresh").click(); await page.waitForTimeout(180);
    assert(reads.length===before && !await loc("#pmTaskRows").innerText(),"无权限区域清空且停止刷新");
    deny=0;fail=0;await page.reload();await visible("#pmCap0");
    deny=401;await loc("#pmRefresh").click();await waitText("#pmGate","登录已失效");
    assert(!await loc("#pmContent").isVisible() && !await page.locator("#pmCap0").count(),"会话过期结束展示");
    deny=0;
    await go("fb-auto-publish-runs.html?view=tasks&result=review&template_id=3&from=2026-12-07&to=2026-12-13");
    await visible("#runRows [data-run]");
    const historyReads=()=>reads.filter(p=>p.includes("/fb-auto-publish/runs?"));
    assert(historyReads().length===1 && historyReads()[0].includes("result=review"),"待核对首屏只查询一页");
    await loc("#nextPage").click(); await waitText("#pageInfo","第 2");
    await page.reload(); await waitText("#pageInfo","第 2");
    assert(await loc("#filterTemplateId").inputValue()==="3" && await loc("#filterStatus").inputValue()==="review","刷新保留页码与待核对筛选");
    await loc(".receipt summary").click(); await waitText(".receipt","本地文案");
    assert(historyReads().at(-1).includes("view=info"),"单条任务按需取文案及尝试记录");
    await loc("#runRows [data-run]").click(); await visible("#runTaskRows [data-task]");
    await page.goBack(); await loc("#runDetailDialog").waitFor({state:"hidden"});
    assert(!page.url().includes("run_id=") && page.url().includes("page=2"),"后退返回原筛选和页码");
    await page.goForward(); await visible("#runTaskRows [data-task]");
    assert(await loc("#detailResult").inputValue()==="review","前进恢复批次筛选");

    const logQuery=page.waitForRequest(r=>r.url().includes("/x-posts/logs?"));
    await go("x-post-logs.html?task_source=auto_publish&run_date=2026-12-14&unknown_outcome=1");
    const x=new URL((await logQuery).url()).searchParams;
    assert(x.get("task_source")==="auto_publish" && x.get("run_date")==="2026-12-14" && x.get("unknown_outcome")==="1","X 日志保留来源、日期与结果条件");
    await go("social-analytics.html?start=2026-12-02&end=2026-12-04&search=original");
    await visible("#report-content");
    await loc("#report-search").fill("draft");
    const report=page.waitForResponse(r=>r.url().includes("/social-analytics/report?"));
    await loc("#refreshPage").click();
    const params=new URL((await report).url()).searchParams;
    assert(params.get("start")==="2026-12-02" && params.get("search")==="original" &&
      await loc("#report-search").inputValue()==="draft","社媒刷新重查已应用条件并保留草稿");
    assert(!errors.length && writes.length===6,"无脚本异常及意外写入");
    return checked;
  } finally {
    save?.release(); workers?.release();
    if (!await promptsBeforeLeaving()) await page.goto("about:blank");
    await page.unroute("**/*",routeHandler);
  }
}
