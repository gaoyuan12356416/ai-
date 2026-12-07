'use strict';
const ROOT='/tiktok-review';
const $=s=>document.querySelector(s);
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const date=x=>x?new Date(x*1000).toLocaleString('zh-CN',{hour12:false}):'—';
let csrf='', accounts=[], config={}, signedIn=false, busy=false;
function notice(text,type=''){const el=$('#notice');el.textContent=text;el.className='notice'+(type?' '+type:'');}
async function api(path,body){
  const response=await fetch(ROOT+'/api/'+path,{method:body===undefined?'GET':'POST',credentials:'same-origin',headers:body===undefined?{}:{'Content-Type':'application/json','X-Review-CSRF':csrf},body:body===undefined?undefined:JSON.stringify(body)});
  const data=await response.json();
  if(!response.ok){const error=new Error(data.message||'操作暂未完成，请稍后再试。');error.status=response.status;error.code=data.error;throw error;}
  return data;
}
const scopeNames={'user.info.basic':'基础资料','user.info.username':'用户名','user.info.profile':'其他资料','user.info.stats':'账号数据','user.account.type':'账号类型','video.publish':'视频发布'};
function status(a){
  if(a.settings.last_check_error)return ['校验未通过','pending'];
  if(!a.settings.profile_checked_at)return ['资料待校验','pending'];
  if(!a.scopes.includes('video.publish'))return ['待补充发布权限','pending'];
  if(a.access_token_expires*1000<=Date.now())return [a.refresh_available?'待校验 / 续期':'需重新授权','pending'];
  return ['已连接','ok'];
}
function render(){
  $('#account-count').textContent=accounts.length;
  $('#publish-count').textContent=accounts.filter(a=>a.scopes.includes('video.publish')).length;
  $('#pending-count').textContent=accounts.filter(a=>status(a)[1]==='pending').length;
  $('#oauth-status').textContent=config.oauth_ready?'官方 OAuth 已配置':'授权配置暂不可用';
  $('#authorize-account').disabled=busy||!config.oauth_ready;
  $('#logout').hidden=!signedIn;
  $('#accounts-body').innerHTML=accounts.map(a=>{
    const state=status(a), username=a.settings.username;
    return `<tr><td><span class="account-name">${esc(a.display_name)}</span><span class="subtle">${username?'@'+esc(username):'用户名尚未读取'}</span></td><td><span class="status ${state[1]}">${state[0]}</span><span class="subtle">${a.first_authorized?'授权已保存':'连接已建立'}</span></td><td>${a.scopes.map(s=>`<span class="scope" title="${esc(s)}">${esc(scopeNames[s]||s)}</span>`).join('')}</td><td>首次：${esc(date(a.first_authorized))}<span class="subtle">最近：${esc(date(a.last_authorized))}</span></td><td>访问凭据到期：${esc(date(a.access_token_expires))}<span class="subtle">${a.refresh_available?'支持按需续期':'续期能力待确认'}${a.refresh_expires?' · 至 '+esc(date(a.refresh_expires)):''}</span></td><td>${esc(date(a.settings.profile_checked_at))}</td><td><div class="row-actions"><button class="small" data-verify="${esc(a.id)}">校验状态</button><button class="small danger" data-disconnect="${esc(a.id)}">解除授权</button></div></td></tr>`;
  }).join('')||'<tr><td colspan="7" class="empty">暂无已授权账号，点击右上角“登录 / 重新授权 TikTok 账号”开始授权。</td></tr>';
  document.querySelectorAll('[data-verify]').forEach(button=>button.onclick=()=>run(button,async()=>{await api('accounts/refresh',{account_id:button.dataset.verify});await load();notice('账号资料与授权状态已校验。','success');}));
  document.querySelectorAll('[data-disconnect]').forEach(button=>button.onclick=()=>{
    const a=accounts.find(x=>x.id===button.dataset.disconnect);
    $('#confirm-body').innerHTML=`<h2>解除 ${esc(a.settings.username?'@'+a.settings.username:a.display_name)} 的授权？</h2><p>将请求 TikTok 撤销连接，并删除服务端保存的账号凭据。如需再次连接，需要重新完成授权。</p><div class="actions"><button id="cancel-disconnect">取消</button><button class="danger" id="confirm-disconnect">确认解除授权</button></div>`;
    $('#cancel-disconnect').onclick=()=>$('#confirm-dialog').close();
    $('#confirm-disconnect').onclick=()=>{$('#confirm-dialog').close();run(button,async()=>{await api('accounts/disconnect',{account_id:a.id});await load();notice('TikTok 已确认解除授权，服务端凭据已删除。','success');});};
    $('#confirm-dialog').showModal();
  });
}
async function load(){
  config=await api('config');
  try{
    const session=await api('session');
    if(session.role==='account_authorizer'){
      const data=await api('workspace');csrf=data.csrf;accounts=data.accounts.filter(a=>a.mode==='live');config=data.config;signedIn=true;
    }else{signedIn=false;accounts=[];csrf='';}
  }catch(error){if(error.status!==401)throw error;signedIn=false;accounts=[];csrf='';}
  render();
}
async function run(button,fn){button.disabled=true;try{await fn();}catch(error){notice(error.message,'error');}finally{if(button.isConnected)button.disabled=false;}}
async function connect(){
  busy=true;render();
  try{const session=await api('accounts/session',{});csrf=session.csrf;signedIn=true;const result=await api('authorize',{mode:'live'});location.assign(result.url);}
  catch(error){busy=false;render();notice(error.message,'error');}
}
$('#authorize-account').onclick=connect;
for(const id of ['refresh-page','refresh-list'])$('#'+id).onclick=()=>run($('#'+id),async()=>{await load();notice('账号列表已刷新。');});
$('#logout').onclick=()=>run($('#logout'),async()=>{await api('logout',{});signedIn=false;accounts=[];csrf='';render();notice('已退出当前页面。服务端授权仍保留；重新授权同一账号可找回连接。');});
(async()=>{
  const result=new URLSearchParams(location.search).get('oauth');
  history.replaceState(null,'',ROOT+'/accounts');
  try{await load();
    if(result==='connected')notice('TikTok 账号授权成功，连接已保存。请把 @用户名告知对接人，随后即可关闭页面。','success');
    else if(result==='declined')notice('已取消授权，尚未新增账号连接。可重新点击授权按钮。');
    else if(result)notice('授权未完成（'+result+'）。请重新发起授权，或联系盈量。','error');
    else notice('本次只需完成账号授权。授权成功后由盈量继续联调，无需操作发布。');
  }catch(error){notice(error.message,'error');}
})();
