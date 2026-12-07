'use strict';
const ROOT='/tiktok-review';
const $=s=>document.querySelector(s);
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let csrf='', workspace=null, pending=null, pollTimer=null, polling=false;
const sampleCaption='[TEST] Yingliang TikTok integration test. Original 8-second review sample. #Yingliang #IntegrationTest';
const accountName=a=>a.settings.username?'@'+a.settings.username:a.display_name;
function notice(text,error=false){$('#notice').textContent=text;$('#notice').classList.toggle('error',error);}
async function api(path,body){
  const response=await fetch(ROOT+'/api/'+path,{method:body===undefined?'GET':'POST',credentials:'same-origin',headers:body===undefined?{}:{'Content-Type':'application/json','X-Review-CSRF':csrf},body:body===undefined?undefined:JSON.stringify(body)});
  const data=await response.json();
  if(!response.ok){const e=new Error(data.message||'请求失败，请稍后再试。');e.code=data.error;e.status=response.status;throw e;}
  return data;
}
async function load(){workspace=await api('workspace');csrf=workspace.csrf;if(workspace.role!=='integration_tester')throw new Error('请使用公司提供的完整测试链接进入。普通审核登录不能开启真实发布。');}
function render(){
  const accounts=workspace.accounts.filter(a=>a.mode==='live');
  $('#logout').hidden=false;
  $('#test-workspace').innerHTML=`<div class="test-columns"><section class="card"><h2>01 · 授权测试账号</h2><p class="muted">登录及权限确认在 TikTok 官方页面完成。</p><button id="connect" ${workspace.config.oauth_ready?'':'disabled'}>连接 TikTok 测试账号 ↗</button><div class="test-accounts">${accounts.map(a=>`<article class="test-account"><h3>${esc(a.display_name)}</h3><strong>${esc(accountName(a))}</strong><p class="test-meta">${a.settings.profile_checked_at?'已读取真实账号资料':'账号资料待刷新'}<br>发布权限：${a.scopes.includes('video.publish')?'已授予':'未授予'}<br>视频设置：${a.settings.settings_checked_at?'已读取 · 最长 '+esc(a.settings.max_video_post_duration_sec)+' 秒':'待刷新'}<br>已授权：${esc(a.scopes.join(', '))}</p><div class="actions"><button class="secondary small" data-refresh="${esc(a.id)}">刷新资料</button><button class="secondary small" data-disconnect="${esc(a.id)}">解除授权</button></div></article>`).join('')||'<div class="notice">还没有连接账号。授权后会返回此页，不会自动发布。</div>'}</div><p class="test-meta">应用 ID：${esc(workspace.config.app_id||'待配置')}<br>样片网址所有权：${workspace.config.sample_url_verified?'TikTok 已验证':'尚未验证'}<br>测试入口有效至：${esc(new Date(workspace.config.test_access_expires*1000).toLocaleString())}</p></section>
  <section class="card"><h2>02 · 预览并确认发布</h2><video class="test-video" controls playsinline preload="metadata" src="${ROOT}/sample.mp4" aria-label="8 秒原创测试样片"></video><p class="test-meta">8 秒 · 720 × 1280 · 原创无音乐审核样片<br>真实公开发布，仅在最后确认后发送。</p><form id="publish-form"><label class="form-field"><span>目标 TikTok 账号</span><select name="account_id" required><option value="">请选择已授权测试账号</option>${accounts.map(a=>`<option value="${esc(a.id)}">${esc(accountName(a))} · ${esc(a.display_name)}</option>`).join('')}</select></label><label class="form-field"><span>发布文案（保留 [TEST] 标记）</span><textarea name="caption" rows="4" maxlength="2200" required>${esc(sampleCaption)}</textarea></label><div class="test-options">
  <label><input type="checkbox" name="disable_comment" checked>关闭评论</label><label><input type="checkbox" name="disable_duet" checked>关闭合拍（Duet）</label><label><input type="checkbox" name="disable_stitch" checked>关闭拼接（Stitch）</label><label><input type="checkbox" name="is_brand_organic">推广本人或自有品牌（Promotional content）</label><label><input type="checkbox" name="is_branded_content">付费品牌合作（Paid partnership）</label><label><input type="checkbox" name="is_ai_generated">内容完全由 AI 生成或经过 AI 大幅修改</label></div><hr><div class="test-options"><label><input type="checkbox" name="rights_confirmed" required>我已预览此原创样片，确认有权向该账号发布。</label><label><input type="checkbox" name="test_account_confirmed" required>我已核对目标账号，这是我有权用于联调的测试账号。</label><label><input type="checkbox" name="consent" required>我理解这是公开发布，确认后会在所选 TikTok 账号创建真实帖子。</label></div><button type="submit" ${accounts.length&&workspace.config.live_publishing&&workspace.config.sample_url_verified?'':'disabled'}>核对发布内容 →</button></form></section></div><section class="card test-receipts"><h2>03 · 真实发布回执</h2><div id="receipts"></div></section>`;
  $('#connect').onclick=()=>action($('#connect'),async()=>{const result=await api('authorize',{mode:'live'});location.assign(result.url);});
  document.querySelectorAll('[data-refresh]').forEach(b=>b.onclick=()=>action(b,async()=>{await api('accounts/refresh',{account_id:b.dataset.refresh});await load();render();notice('真实账号资料和可用发布设置已刷新。');}));
  document.querySelectorAll('[data-disconnect]').forEach(b=>b.onclick=()=>{const a=accounts.find(x=>x.id===b.dataset.disconnect);confirmDialog(`<h2>解除 ${esc(accountName(a))} 的授权？</h2><p>将请求 TikTok 撤销此连接并删除本地令牌。已发布帖子及发布回执会保留。</p>`, '确认解除授权',()=>action(b,async()=>{await api('accounts/disconnect',{account_id:a.id});await load();render();notice('TikTok 已确认解除授权。');}));});
  $('#publish-form').onsubmit=prepare;
  $('#publish-form [name=account_id]').onchange=()=>{
    const a=accounts.find(x=>x.id===$('#publish-form [name=account_id]').value);
    for(const key of ['comment','duet','stitch']){const input=$('#publish-form [name=disable_'+key+']');input.disabled=!!a?.settings[key+'_disabled'];if(input.disabled)input.checked=true;}
  };
  renderReceipts();
}
const labels={SUBMITTING:'提交中',PROCESSING:'TikTok 已接收，等待处理',PROCESSING_DOWNLOAD:'TikTok 正在下载样片',PUBLISH_COMPLETE:'TikTok 已确认发布完成',FAILED:'TikTok 已确认发布失败',REJECTED:'TikTok 拒绝了发布请求',OUTCOME_UNKNOWN:'结果待核对 · 不可重复提交',SEND_TO_USER_INBOX:'已发送至收件箱（非公开发布成功）'};
function renderReceipts(){
  $('#receipts').innerHTML=workspace.live_posts.map(p=>`<article class="test-receipt"><span class="tag">${esc(labels[p.status]||p.status)}</span><h3>${esc(p.account_name)}</h3><pre>${esc(p.caption)}</pre><p class="test-meta">回执：${esc(p.id)}<br>时间：${esc(new Date(p.created*1000).toLocaleString())}<br>TikTok 任务：${esc(p.share_id||'尚未取得')}<br>请求 ID：${esc(p.request_id||'未返回')}${p.platform_code?'<br>平台错误码：'+esc(p.platform_code):''}${p.reason?'<br>原因：'+esc(p.reason):''}</p>${p.post_ids.length?`<p>帖子 ID：${p.post_ids.map(x=>esc(x)).join(', ')}</p>`:''}${p.status==='PUBLISH_COMPLETE'&&!p.post_ids.length?'<p>平台确认发布完成，公开帖子 ID 尚待返回，请约三分钟后查询。</p>':''}${p.status==='OUTCOME_UNKNOWN'?'<div class="notice amber">提交结果不确定，系统不会自动重发。请账号持有人核对 TikTok 主页，并把此回执发给盈量排查。</div>':''}${p.share_id?`<button class="secondary small" data-status="${esc(p.id)}">查询平台状态</button>`:''}</article>`).join('')||'<p class="muted">尚未提交真实发布。只有完成最终确认才会创建回执。</p>';
  document.querySelectorAll('[data-status]').forEach(b=>b.onclick=()=>action(b,async()=>{await api('test/posts/status',{post_id:b.dataset.status});await load();renderReceipts();notice('已查询 TikTok 平台状态。');}));
}
async function action(button,fn){button.disabled=true;try{await fn();}catch(e){notice(e.message,true);}finally{if(button.isConnected)button.disabled=false;}}
function confirmDialog(html,label,fn){$('#confirm-body').innerHTML=html+'<div class="actions"><button id="cancel-confirm" class="secondary">取消</button><button id="accept-confirm"></button></div>';$('#accept-confirm').textContent=label;$('#cancel-confirm').onclick=()=>$('#confirm-dialog').close();$('#accept-confirm').onclick=async()=>{$('#confirm-dialog').close();await fn();};$('#confirm-dialog').showModal();}
function prepare(event){
  event.preventDefault();const form=event.currentTarget;const a=workspace.accounts.find(x=>x.id===form.elements.account_id.value);
  if(!a||!a.scopes.includes('video.publish')){notice('请选择已授予视频发布权限的真实账号。',true);return;}
  const caption=form.elements.caption.value.trim();if(!caption.startsWith('[TEST]')){notice('请保留文案开头的 [TEST] 标记。',true);return;}
  pending={account_id:a.id,material_id:'review-sample-v1',caption,operation_id:crypto.randomUUID(),confirmed_account:accountName(a)};
  for(const key of ['disable_comment','disable_duet','disable_stitch','is_brand_organic','is_branded_content','is_ai_generated','rights_confirmed','test_account_confirmed','consent'])pending[key]=form.elements[key].checked;
  const interactions=['comment','duet','stitch'].map((x,i)=>['评论','Duet','Stitch'][i]+'：'+(pending['disable_'+x]?'关闭':'开启')).join(' · ');
  confirmDialog(`<h2>向 ${esc(accountName(a))} 公开发布？</h2><p>8 秒原创测试样片 · 真实 TikTok 帖子</p><div class="test-confirm-caption">${esc(caption)}</div><p>${esc(interactions)}</p><p class="test-meta">自有品牌：${pending.is_brand_organic?'是':'否'} · 品牌合作：${pending.is_branded_content?'是':'否'} · AI 内容：${pending.is_ai_generated?'是':'否'}</p><p>点击下方按钮才会提交。已成功或结果未明的同一样片不会重复发送。</p>`, '确认公开发布测试样片',()=>action(form.querySelector('button[type=submit]'),async()=>{const result=await api('test/posts',pending);await load();renderReceipts();$('#receipts').scrollIntoView({behavior:'smooth',block:'start'});notice(result.reused?'已取回原提交回执，没有重复发送。':'已记录提交结果，请查看下方真实回执。');}));
}
async function poll(){
  if(polling||document.hidden||!workspace)return;polling=true;
  try{for(const p of workspace.live_posts.filter(x=>x.share_id&&!['FAILED','REJECTED','SEND_TO_USER_INBOX'].includes(x.status)&&!(x.status==='PUBLISH_COMPLETE'&&x.post_ids.length))){await api('test/posts/status',{post_id:p.id});}await load();renderReceipts();}catch(e){notice(e.message+' 原回执已保留。',true);}finally{polling=false;}
}
async function boot(){
  const invite=new URLSearchParams(location.hash.slice(1)).get('invite');const oauth=new URLSearchParams(location.search).get('oauth');
  history.replaceState(null,'',ROOT+'/test');
  try{
    try{await load();}catch(e){if(!invite)throw e;const result=await api('test/login',{invite});csrf=result.csrf;await load();}
    render();notice(oauth==='connected'?'真实 TikTok 授权已完成。请先核对账号资料；尚未发布任何内容。':oauth==='declined'?'已取消 TikTok 授权，可以重新连接。':oauth?'授权尚未完成：'+oauth+'。请重新连接或联系盈量。':'独立联调入口已就绪。先连接测试账号，发布前还需主动确认。',!!oauth&&!['connected','declined'].includes(oauth));
    pollTimer=setInterval(poll,30000);
  }catch(e){notice(e.status===401?'请通过公司提供的完整测试链接进入；若会话已过期，请重新打开原链接。':e.message,true);}
}
$('#logout').onclick=()=>confirmDialog('<h2>退出测试？</h2><p>将清除当前会话及本地令牌。平台授权不会自动撤销，真实发布回执会保留。需要撤销平台授权时，请先使用“解除授权”。</p>','确认退出',async()=>{try{await api('logout',{});clearInterval(pollTimer);workspace=null;$('#test-workspace').innerHTML='';$('#logout').hidden=true;notice('已退出测试。再次进入请使用原测试链接。');}catch(e){notice(e.message,true);}});
boot();
