// Run with node. Exercise the public rendering helpers without a live account.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const source=fs.readFileSync(__dirname+"/comment-watch.js","utf8");
const context={};
vm.runInNewContext(source.slice(source.indexOf("function readIssue"),source.indexOf("async function api")),context);
const fb=context.errorCounts("fb",{visited:4015,ok:2836,errors:{
  missing_pages_read_user_content:546,no_page_authorization:351,"http_403:4":271,"http_400:10":11
}});
assert.equal(fb.get("Meta 应用限流"),271);
assert.equal([...fb.values()].reduce((a,b)=>a+b,0),1179);
assert.equal(context.errorCounts("x",{visited:91,ok:89,errors:{"http_503:api":1,ConnectionError:1}}).size,2);
assert.equal(context.errorCounts("x",{visited:91,ok:91,waiting:81,errors:{}}).size,0);
assert.equal(context.errorCounts("fb",{visited:41,ok:32,errors:{limited:6}}).get("其他异常"),3);
console.log("OK: error breakdown, unreported remainder and pending authorizations");
