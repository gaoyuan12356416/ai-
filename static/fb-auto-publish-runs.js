(() => {
  "use strict";
  const {api, API_BASE, escapeHtml: esc, byId: $} = window.FBAutoPublishUI;
  const summary = window.FBRunSummary;
  const states = {awaiting_selection:"排队待筛选", selecting:"正在筛选", running:"执行中", waiting:"等待执行", scheduled:"等待排期", paused:"已暂停", stopped:"已停止",
    attention_required:"待处理", completed:"已完成", partial_failed:"部分失败", failed:"失败", cancelled:"已取消"};
  const taskStates = {planned:"待制作", preparing:"制作中", late_preparing:"制作迟到", queued:"已入队", ready:"已备好",
    waiting_publish:"已备好，等待发布", ready_to_publish:"已备好，等待执行", running:"提交中", submitted:"已提交 Meta",
    unknown:"结果待确认", published:"已发布", failed:"失败", failed_without_retry:"失败（禁止重试）", skipped:"已跳过", cancelled:"已取消"};
  const attemptStates = {accepted:"Meta 已接受", success:"已接受", unknown:"待核对", hold:"待核对",
    definite_failure:"明确失败", credential_failure:"授权失败", started:"已开始"};
  const clock = new Intl.DateTimeFormat("zh-CN",{timeZone:"Asia/Shanghai",dateStyle:"short",timeStyle:"medium",hour12:false});
  const format = (v, fmt=clock) => v && Number.isFinite(Date.parse(v)) ? fmt.format(new Date(v)) : "—";
  const secondary = value => value ? '<div class="secondary">'+esc(value)+'</div>' : "";
  const empty = (cols, text) => '<tr><td class="empty" colspan="'+cols+'">'+esc(text)+'</td></tr>';
  const trigger = t => ({auto:"自动定时",manual:"手动执行"})[t] || t || "—";
  const batchTrigger = row => ({drama:"爆款剧发布",material:"爆款素材发布"})[row.candidate_kind] || trigger(row.trigger_type);
  const triggerTime = row => row.submitted_at_utc || row.created_at_utc;
  const planReasons = {fb_auto_catalog_refresh_pending:"等待素材目录刷新", fb_social_revenue_window_not_ready:"等待收入数据补齐",
    fb_auto_metric_window_not_ready:"等待指标数据补齐", fb_auto_template_deleted:"模板已删除", fb_auto_manual_template_disabled:"模板已停用", fb_auto_due_slot_template_changed:"模板版本已变更"};
  const openPlan = row => row.isPlan && ["pending","preparing"].includes(row.status);
  let refreshTimer;

  function planRow(plan) {
    const reason=plan.error_message || planReasons[plan.error_code] || plan.error_code;
    const retry=plan.status==="pending" && plan.available_at_utc;
    const message=plan.status==="preparing" ? "正在匹配 Page 和素材" : reason || (openPlan(plan) ? "计划已接收" : "计划已结束");
    return '<tr><td>'+esc(format(plan.created_at_utc))+secondary("提交时间")+'</td><td><strong>'+esc(plan.name)+'</strong>'+
      secondary("计划 #"+plan.manual_plan_id+" · v"+plan.template_version)+'</td><td>'+esc(batchTrigger(plan))+'</td><td>—</td><td>'+
      '<span class="badge">'+esc(states[plan.display_status])+'</span></td><td>'+esc(message)+
      secondary(retry ? "可重试时间 "+format(retry) : plan.status==="preparing" && reason ? "上次等待原因 · "+reason : "")+
      '</td><td>'+esc(openPlan(plan) ? "—" : format(plan.updated_at_utc))+'</td><td>—</td></tr>';
  }

  function templateOptions(runs) {
    const select = $("filterTemplateId"), selected = select.value;
    const names = new Map(runs.map(r => [String(r.template_id),r.name || "未命名模板"]));
    for (const t of state.templates) names.set(String(t.id || t.template_id),t.name || "未命名模板");
    if (selected && !names.has(selected)) names.set(selected,"模板");
    select.replaceChildren(new Option("全部模板",""));
    for (const [id,name] of [...names].sort((a,b) => a[1].localeCompare(b[1],"zh-CN"))) {
      select.add(new Option(name+" (#"+id+")",id));
    }
    select.value=selected;
  }

  function batchRow(r) {
      if (r.isPlan) return planRow(r);
      const c=r.task_counts;
      const planned=r.schedule_policy==="target_midnight_v1" ? "各 Page 独立排期" : "计划 "+format(r.planned_publish_at_utc);
      return '<tr><td>'+esc(format(triggerTime(r)))+secondary(planned)+'</td><td><strong>'+esc(r.name)+'</strong>'+
        secondary((r.manual_plan_id ? "计划 #"+r.manual_plan_id+" → " : "")+"批次 #"+r.id+" · v"+r.template_version)+'</td><td>'+esc(batchTrigger(r))+'</td><td><strong>'+
        (c ? "已发布 "+esc(c.published)+" / "+esc(c.total) : "—")+'</strong>'+
        secondary("创建时 "+r.total_pages+" 个 Page，可发 "+r.publishable_pages+"，缺授权 "+r.missing_token_pages)+'</td><td>'+
        summary.status(r)+'</td><td>'+summary.counts(r)+'</td><td>'+esc(format(summary.completed(r)))+
        '</td><td><button type="button" class="button small" data-run="'+esc(r.id)+'">查看详情</button></td></tr>';
  }

  const results = {review:"全部待核对", unknown:"结果未知", checking:"其他标记待确认", submitted:"已提交 Meta",
    published:"已发布",failed:"失败",skipped:"已跳过",waiting:"待制作 / 排队",running:"制作或提交中",ready:"已备好",cancelled:"已取消"};
  const fields = {template_id:"filterTemplateId",trigger_type:"filterTriggerType",from:"filterFrom",to:"filterTo"};
  const taskHeaders = ["Page / 任务","剧 / 素材","计划发布时间","准备 / 发布","状态","结果 / Facebook 帖子"];
  const runHeaders = Array.from($("runRows").closest("table").querySelectorAll("th"), th=>th.textContent);
  const counts = ["totalCount","activeCount","completedCount","attentionCount"];
  const state = {templates:[], view:"batches", applied:{}, page:1, requests:new Map(), blocked:false};
  const initial = new URLSearchParams(location.search);
  const positive = value => /^[1-9]\d{0,18}$/.test(value || "") ? value : "";

  function revoke(status) {
    state.blocked = true;
    for (const controller of state.requests.values()) controller.abort();
    state.requests.clear();
    clearTimeout(refreshTimer);
    $("runDetailDialog").close();
    $("runDetailDialog").replaceChildren();
    $("pageRoot").replaceChildren();
    $("pageRoot").classList.add("hidden");
    $(status===401 ? "loginGate" : "permissionGate").classList.remove("hidden");
  }

  async function read(key, params, success, fail) {
    if (state.blocked) return;
    state.requests.get(key)?.abort();
    const controller = new AbortController();
    state.requests.set(key,controller);
    const timeout = setTimeout(()=>controller.abort(),20000);
    try {
      const data = await api(API_BASE+"/runs?"+new URLSearchParams(params),{signal:controller.signal});
      if (state.requests.get(key)!==controller) return;
      if (!data.ok) throw new Error("没有取得完整记录，请刷新。");
      success(data);
    } catch (error) {
      if (state.requests.get(key)!==controller) return;
      if ([401,403].includes(error.status)) return revoke(error.status);
      fail(controller.signal.aborted ? "查询超时，请缩小范围或重试。" : error.message);
    } finally {
      clearTimeout(timeout);
      if (state.requests.get(key)===controller) state.requests.delete(key);
    }
  }

  function writeUrl() {
    const q = new URLSearchParams(state.applied);
    if (state.page>1) q.set("page",state.page);
    if (state.run) {
      q.set("run_id",state.run);
      if (state.detailPage>1) q.set("detail_page",state.detailPage);
      if ($("detailResult").value) q.set("detail_result",$("detailResult").value);
    }
    history.replaceState(history.state,"",location.pathname+"?"+q);
  }

  function options(node, labels, title) {
    node.replaceChildren(new Option(title,""));
    for (const [key,label] of Object.entries(labels)) node.add(new Option(label,key));
  }
  function choose(view) {
    const tasks = view==="tasks";
    state.view = view;
    state.fields = tasks ? {...fields,result:"filterStatus",task_id:"filterTaskId",page_id:"filterPageId"}
                         : {...fields,status:"filterStatus",plan_id:"filterPlanId"};
    for (const id of ["filterTaskId","filterPageId","filterPlanId"]) {
      $(id).parentElement.hidden = $(id).disabled = !Object.values(state.fields).includes(id);
    }
    $("tasksView").setAttribute("aria-pressed",String(tasks));
    $("batchesView").setAttribute("aria-pressed",String(!tasks));
    $("scopeNote").textContent = tasks ? "按北京时间计划日筛选，缺计划时间时使用创建日。待核对含结果未知和其他待确认标记。"
      : "按北京时间触发日筛选，手动计划按提交时间。排队和筛选期间每 30 秒刷新。";
    $("listTitle").textContent = tasks ? "发布任务" : "批次与手动计划";
    const labels = tasks ? ["任务总数","制作或提交中","已发布","待核对"] : ["批次与计划","正在执行","已完成","失败 / 待处理"];
    counts.forEach((id,i)=>$(id).previousElementSibling.textContent=labels[i]);
    $("filterStatus").previousElementSibling.textContent = tasks ? "任务结果" : "批次状态";
    options($("filterStatus"),tasks ? results : states,tasks ? "全部结果" : "全部状态");
    state.headers = tasks ? ["模板 / 批次", ...taskHeaders, "操作"] : runHeaders;
    $("runRows").closest("table").tHead.rows[0].innerHTML = state.headers.map(v=>"<th>"+esc(v)+"</th>").join("");
  }

  function inputs() {
    const values = {view:state.view};
    for (const [key,id] of Object.entries(state.fields)) if ($(id).value) values[key] = $(id).value;
    return values;
  }
  function draftNote() {
    const dirty = JSON.stringify(inputs())!==JSON.stringify(state.applied);
    $("listNote").hidden = !dirty;
    $("listNote").textContent = dirty ? "筛选尚未应用，当前数据使用上次查询条件。" : "";
  }
  function apply() {
    const values = inputs();
    if (values.from && values.to && values.to<values.from) {
      $("filterTo").setCustomValidity("结束日期不能早于开始日期");
      $("filterTo").reportValidity();
      return;
    }
    state.applied = values; state.page=1;
    draftNote(); writeUrl(); refresh();
  }
  function pager(prefix, data) {
    const [info,prev,next] = prefix ? [prefix+"PageInfo",prefix+"Prev",prefix+"Next"] : ["pageInfo","prevPage","nextPage"];
    $(prev).disabled = !data || data.page<=1;
    $(next).disabled = !data || data.page>=data.pages;
    $(info).textContent = data ? "第 "+data.page+" / "+data.pages+" 页，共 "+data.total+" 条" : "正在读取…";
  }
  function labelRows(body, headers) {
    for (const row of body.rows) Array.from(row.cells).forEach((cell,i)=>{
      if (cell.colSpan===1) cell.dataset.label=headers[i];
    });
  }

  function receipt(task) {
    const address = window.FBPostAddress("",task.graph_object_id);
    return (address ? '<a target="_blank" rel="noopener noreferrer" href="'+esc(address)+'">打开 Facebook 帖子</a>' : "暂无帖子地址")+
      secondary(task.graph_object_id && "平台编号 "+task.graph_object_id)+secondary(task.error_code || task.skip_reason)+
      '<details class="receipt" data-task="'+esc(task.id)+'"><summary>文案、选材与发布尝试</summary><div></div></details>';
  }
  function taskRow(t, list) {
    const name = esc(t.name)+secondary("批次 #"+t.run_id+" · v"+t.template_version);
    const status = taskStates[t.schedule_state] || taskStates[t.status] || t.status;
    return "<tr>"+(list ? "<td>"+name+"</td>" : "")+
      "<td>"+esc(t.page_id)+secondary("任务 #"+t.id)+"</td><td>剧 "+esc(t.content_id || "—")+
      secondary("素材 "+(t.material_id || "—"))+"</td><td>"+esc(format(t.planned_publish_at_utc))+
      (!t.planned_publish_at_utc ? secondary("创建 "+format(t.created_at_utc)) : "")+"</td><td>"+
      esc(t.prepared_at_utc ? "已备好 "+format(t.prepared_at_utc) : t.prepared_profile || "—")+
      secondary(t.completed_at_utc && "任务结束 "+format(t.completed_at_utc))+"</td><td>"+
      esc(status)+(t.unknown_outcome && t.status!=="unknown" ? secondary("结果待确认") : "")+"</td><td>"+
      receipt(t)+"</td>"+(list ? '<td><button type="button" class="button small" data-run="'+esc(t.run_id)+'">查看批次</button></td>' : "")+"</tr>";
  }
  function showInfo(details, page) {
    const box = details.querySelector("div");
    box.textContent="正在读取…";
    read(details,{view:"info",task_id:details.dataset.task,page},data=>{
      box.replaceChildren();
      for (const value of [data.title, data.message, data.reason && "选材依据 · "+data.reason,
          data.error, "发布尝试 "+data.total+" 次", ...data.items.map(a=>format(a.created_at_utc)+" · "+
          (attemptStates[a.result_kind] || a.result_kind)+(a.error_code ? " · "+a.error_code : ""))]) {
        if (value) box.append(Object.assign(document.createElement("p"),{textContent:value}));
      }
      for (const [to,label] of [[page-1,"上一页"],[page+1,"下一页"]]) {
        if (to>0 && to<=data.pages) box.append(Object.assign(document.createElement("button"),{type:"button",
          className:"button small",textContent:label,onclick:()=>showInfo(details,to)}));
      }
    },message=>box.textContent=message+" 收起再展开可重试。");
  }
  document.addEventListener("toggle",event=>{
    if (event.target.matches("details[data-task]") && event.target.open) showInfo(event.target,1);
  },true);

  function refresh(quiet=false) {
    clearTimeout(refreshTimer);
    if (state.blocked) return;
    if (quiet && (document.hidden || $("runDetailDialog").open || $("runRows").querySelector("details[open]"))) {
      refreshTimer=setTimeout(()=>refresh(true),30000);
      return;
    }
    if (!quiet) {
      $("runRows").innerHTML=empty(8,"正在读取…");
      counts.forEach(id=>$(id).textContent="—");
      pager("");
    }
    return read("list",{...state.applied,page:state.page},data=>{
      state.templates=data.templates;
      templateOptions(data.items);
      state.page=data.page;
      [data.total,data.stats.active,data.stats.completed,data.stats.attention].forEach((n,i)=>{
        $(counts[i]).textContent=Number(n).toLocaleString("zh-CN");
      });
      $("runRows").innerHTML=data.items.map(r=>state.view==="tasks" ? taskRow(r,true) : batchRow(r)).join("") ||
        empty(8,"没有符合条件的记录");
      labelRows($("runRows"),state.headers);
      pager("",data);
      writeUrl(); draftNote();
      if (data.polling) refreshTimer=setTimeout(()=>refresh(true),30000);
    },message=>{
      if (!quiet) $("runRows").innerHTML=empty(8,message);
      else refreshTimer=setTimeout(()=>refresh(true),30000);
      $("pageInfo").textContent=quiet ? "刷新失败，显示上次结果。"+message : "读取失败，请重试";
    });
  }
  function loadDetail(page) {
    if (!state.run || state.blocked) return;
    const params = {view:"detail",run_id:state.run,page};
    if ($("detailResult").value) params.result=$("detailResult").value;
    $("runTaskRows").innerHTML=empty(6,"正在读取 Page 任务…");
    pager("task");
    read("detail",params,data=>{
      const run=data.run;
      state.detailPage=data.page;
      $("runDetailSubtitle").textContent=(run.name || "模板")+" · v"+run.template_version+" · "+trigger(run.trigger_type);
      $("runDetailFacts").innerHTML=summary.status(run)+summary.counts(run)+secondary("触发 "+format(triggerTime(run))+
        " · 完成 "+format(summary.completed(run)));
      $("runTaskRows").innerHTML=data.items.map(t=>taskRow(t,false)).join("") || empty(6,"该批次无符合条件的任务");
      labelRows($("runTaskRows"),taskHeaders);
      pager("task",data); writeUrl();
    },message=>{
      $("runDetailSubtitle").textContent="读取失败";
      $("runDetailFacts").replaceChildren();
      $("runTaskRows").innerHTML=empty(6,message);
      $("taskPageInfo").textContent="关闭后重新进入可重试";
    });
  }
  function showRun(id, page=1, result="") {
    if (!positive(id) || state.blocked) return;
    state.run=id;
    state.detailPage=page;
    $("runDetailTitle").textContent="运行详情 · #"+id;
    $("runDetailSubtitle").textContent="正在读取…";
    $("runDetailFacts").replaceChildren();
    $("runSnapshot").textContent=$("pageNotes").textContent="";
    for (const name of ["configDetails","extraPages"]) $(name).open=false;
    $("detailResult").value=result;
    const dialog=$("runDetailDialog");
    dialog.showModal(); dialog.scrollTop=0;
    writeUrl(); loadDetail(page);
  }
  function loadExtras(page) {
    if (!state.run) return;
    pager("extra"); $("pageNotes").textContent="";
    read("extras",{view:"extras",run_id:state.run,page},data=>{
      state.extraPage=data.page;
      $("pageNotes").textContent=data.items.map(row=>"Page "+row.page_id+" · "+
        (row.kind==="waiting" ? "等待素材 · "+format(new Date(Number(row.next_check)*1000).toISOString()) :
        "跳过 · "+(row.reason || "—"))).join("\n") || "暂无其他 Page 记录";
      pager("extra",data);
    },message=>$("extraPageInfo").textContent=message);
  }

  async function init() {
    let auth;
    try { auth=await api("/api/ui/topbar"); } catch (_) { auth={authenticated:false}; }
    void QuickNav.render({container:"#quickNav",auth,activeKey:"fbAutoPublishRuns"}).catch(()=>{});
    UiTopbar.render({auth,userCard:"#userCard",authButton:"#authButton",refreshButton:"#refreshPage"});
    $("authButton").onclick=()=>UiTopbar.handleAuthAction({auth,api});
    if (!auth.authenticated) { $("loginGate").classList.remove("hidden"); return; }
    if (!(auth.user?.is_admin || auth.user?.permissions?.fb_page_posts)) { $("permissionGate").classList.remove("hidden"); return; }
    $("pageRoot").classList.remove("hidden");
    const id=positive(initial.get("template_id"));
    if (id) $("filterTemplateId").add(new Option("模板 #"+id,id,false,true));
    options($("detailResult"),results,"全部结果");
    choose(initial.get("view")==="tasks" ? "tasks" : "batches");
    for (const [key,field] of Object.entries(state.fields)) {
      if (key!=="template_id" && initial.has(key)) $(field).value=initial.get(key);
    }
    state.page=Number(positive(initial.get("page")) || 1);
    state.applied=inputs();
    if (!$("runFilters").reportValidity()) return;
    if (state.applied.from && state.applied.to && state.applied.to<state.applied.from) return apply();
    void refresh();
    const run=positive(initial.get("run_id"));
    if (run) showRun(run,Number(positive(initial.get("detail_page")) || 1),initial.get("detail_result") || "");
  }
  for (const mode of ["batches","tasks"]) {
    $(mode+"View").onclick=()=>{
      if (state.view===mode || !$("runFilters").reportValidity()) return;
      if ($("filterFrom").value && $("filterTo").value && $("filterFrom").value>$("filterTo").value) return apply();
      choose(mode); apply();
    };
  }
  $("runFilters").onsubmit=event=>{event.preventDefault();apply();};
  $("runFilters").oninput=()=>{$("filterTo").setCustomValidity("");draftNote();};
  $("resetFilters").onclick=()=>{
    for (const id of [...Object.values(fields),"filterTaskId","filterPageId","filterPlanId","filterStatus"]) $(id).value="";
    $("filterTo").setCustomValidity(""); apply();
  };
  $("reloadRuns").onclick=()=>refresh();
  $("prevPage").onclick=()=>{state.page--;writeUrl();refresh();};
  $("nextPage").onclick=()=>{state.page++;writeUrl();refresh();};
  $("runRows").onclick=event=>{
    const button=event.target.closest("[data-run]");
    if (button) {
      history.pushState({fbHistoryDetail:true},"",location.href);
      showRun(button.dataset.run,1,state.applied.result || "");
    }
  };
  $("closeRunDetail").onclick=()=>$("runDetailDialog").close();
  $("runDetailDialog").onclose=()=>{
    if (state.blocked || $("runDetailDialog").open) return;
    for (const key of ["detail","extras","config"]) {
      state.requests.get(key)?.abort(); state.requests.delete(key);
    }
    state.run=null;
    if (history.state?.fbHistoryDetail) history.back();
    else writeUrl();
  };
  window.addEventListener("popstate",()=>{
    if (state.blocked) return;
    const params=new URLSearchParams(location.search), run=positive(params.get("run_id"));
    if (run && !$("runDetailDialog").open) {
      showRun(run,Number(positive(params.get("detail_page")) || 1),params.get("detail_result") || "");
    } else if (!run) $("runDetailDialog").close();
  });
  $("detailResult").onchange=()=>loadDetail(1);
  $("taskPrev").onclick=()=>loadDetail(state.detailPage-1);
  $("taskNext").onclick=()=>loadDetail(state.detailPage+1);
  $("configDetails").ontoggle=()=>{
    if ($("configDetails").open && state.run) {
      $("runSnapshot").textContent="正在读取…";
      read("config",{view:"config",run_id:state.run},data=>{
        $("runSnapshot").textContent=JSON.stringify(data.config,null,2);
      },message=>$("runSnapshot").textContent=message);
    }
  };
  $("extraPages").ontoggle=()=>{if ($("extraPages").open) loadExtras(1);};
  $("extraPrev").onclick=()=>loadExtras(state.extraPage-1);
  $("extraNext").onclick=()=>loadExtras(state.extraPage+1);
  void init();
})();
