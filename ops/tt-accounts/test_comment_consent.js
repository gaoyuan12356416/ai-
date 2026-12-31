// Run with node from any directory. No OAuth request leaves this test.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const html = fs.readFileSync(path.join(__dirname,"../../static/tt-accounts.html"),"utf8");
const code = fs.readFileSync(path.join(__dirname,"../../static/tt-accounts.js"),"utf8");
const elements = new Map();
for (const [,id] of html.matchAll(/id="([^"]+)"/g)) elements.set(id, {
  classList:{remove(){}}, addEventListener(type,fn){this[type]=fn}, scrollIntoView(){this.scrolled=true}
});
async function test(button) {
  const config = {client_id:"business",callback_url:"https://example.com/tt-oauth/callback",configured:true,direct_post_configured:true};
  const requests=[],jumps=[];
  const direct = button==="directAuthorize";
  const auth = new URL("https://www.tiktok.com/v2/auth/authorize/");
  auth.search = new URLSearchParams({client_key:direct?"direct":config.client_id,
    state:"single-use",redirect_uri:config.callback_url,disable_auto_auth:"1",response_type:"code",
    scope:direct?"user.info.basic,video.publish":"user.info.basic,user.info.username,video.publish"});
  const ctx = {
    URL,URLSearchParams,document:{getElementById:id=>elements.get(id)},
    location:{hash:"#comment-auth",search:"",assign:url=>jumps.push(new URL(url))},
    window:{UiTopbar:{render(){}},QuickNav:{render(){}}},
    fetch:async (target,opts)=>{
      requests.push([target,opts]);
      return {ok:true,json:async()=>target.endsWith("/topbar")?{authenticated:true,user:{is_admin:true}}:
        target.endsWith("/config")?config:target.endsWith("/authorize")?{authorization_url:auth.href}:
        {items:[{scopes:["video.publish"]},{scopes:["comment.list","comment.list.manage","video.publish"]}]}}
    }
  };
  vm.runInNewContext(code,ctx);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(elements.get(button).disabled,false);
  assert.match(elements.get("commentStatus").textContent,/1 \/ 2/);
  assert.match(elements.get("accountRows").innerHTML,/未完整授权评论巡检/);
  assert.equal(elements.get("comment-auth").scrolled,true);
  assert.equal(jumps.length,0);
  await elements.get(button).click();
  assert.equal(requests.at(-1)[0],direct?"/api/tt-accounts/direct-post/authorize":"/api/tt-accounts/authorize");
  assert.equal(requests.at(-1)[1].method,"POST");
  if(button==="authorizeComments")auth.searchParams.set("scope",auth.searchParams.get("scope")+",video.list,comment.list,comment.list.manage");
  assert.deepEqual(jumps.map(url=>url.href),[auth.href]);
}
(async()=>{
  for(const button of ["authorizeComments","authorizeAccount","directAuthorize"])await test(button);
  console.log("OK: comments, ordinary publishing, Direct Post");
})().catch(e=>{console.error(e);process.exitCode=1});
