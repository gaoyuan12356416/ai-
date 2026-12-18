/* Offline integration tests: execute shipped scripts and operator event handlers with an inert DOM and mock HTTP boundary. */
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict'),{webcrypto}=require('node:crypto');
const root=path.resolve(__dirname,'..'),staticRoot=path.join(root,'static'),read=name=>fs.readFileSync(path.join(staticRoot,name),'utf8'),clone=value=>JSON.parse(JSON.stringify(value));
const results=[];const settle=async()=>{for(let i=0;i<40;i++)await Promise.resolve();};
async function environment({admin=false,accountPage=admin,draft=null}={}){
 const nodes=new Map(),storage=new Map(),calls=[],events=new Map();let anonymous=0;const posts=[];
 const attrs=source=>Object.fromEntries([...source.matchAll(/([\w:-]+)(?:="([^"]*)")?/g)].map(m=>[m[1],m[2]??'']));
 function node(tag='div',id=''){
  const handlers=new Map(),classes=new Set();let html='';
  const n={id,tagName:tag.toUpperCase(),value:'',textContent:'',hidden:false,disabled:false,checked:false,isConnected:true,dataset:{},files:[],children:[],
   classList:{add:(...a)=>a.forEach(x=>classes.add(x)),remove:(...a)=>a.forEach(x=>classes.delete(x)),toggle:(x,v)=>{if(v===undefined)v=!classes.has(x);v?classes.add(x):classes.delete(x);return v;},contains:x=>classes.has(x)},
   setAttribute:()=>{},removeAttribute:()=>{},focus:()=>{},showModal:()=>{},pause:()=>{},load:()=>{},
   addEventListener:(t,fn)=>{if(!handlers.has(t))handlers.set(t,[]);handlers.get(t).push(fn);},
   close:()=>{for(const fn of handlers.get('close')||[])fn({});n.remove();},remove:()=>{n.isConnected=false;nodes.delete(n.id);},
   appendChild:c=>{n.children.push(c);nodes.set(c.id,c);},
   querySelectorAll:selector=> selector==='[data-xp-close]'?[]:[],querySelector:selector=>selector==='.xp-notice'?node('div'):null,
   click:()=>n.disabled?undefined:n.onclick?.({target:n,preventDefault:()=>{}}),
   closest:selector=>selector==='button'?n:null,
   dispatchEvent:event=>n['on'+event.type]?.({target:n}),
   setRangeText:(text,start,end)=>{n.value=n.value.slice(0,start)+text+n.value.slice(end);},handlers,
  };
  Object.defineProperty(n,'innerHTML',{get:()=>html,set:value=>{html=value;for(const match of value.matchAll(/<(input|textarea|select|button|div|span|section|article|tbody|a|fieldset|h2|strong|h1|p|nav)\b([^>]*)>/g)){const at=attrs(match[2]);if(!at.id)continue;const child=nodes.get(at.id)||node(match[1],at.id);child.disabled='disabled'in at;child.checked='checked'in at;child.hidden='hidden'in at;if('value'in at)child.value=at.value;for(const [k,v] of Object.entries(at))if(k.startsWith('data-'))child.dataset[k.slice(5).replace(/-([a-z])/g,(_,x)=>x.toUpperCase())]=v;nodes.set(at.id,child);}
   for(const m of value.matchAll(/<textarea\b[^>]*id="([^"]+)"[^>]*>([\s\S]*?)<\/textarea>/g))nodes.get(m[1]).value=m[2];
  }});if(id)nodes.set(id,n);return n;
 }
 const body=node('body','body');body.innerHTML=read(accountPage?'x-account-list.html':'x-video-publish.html');
 const auth={authenticated:true,user:{is_admin:admin,user_id:'owner-1',tenant_key:'tenant-1',permissions:{x_accounts:true}}};
 const accounts=[{account_id:'1',x_user_id:'1900000000000000001',display_name:'Account A',username:'a',language:'en',eligible:true,status:'active',publish_approved:true,caption_template:'default A {name} {url}',config_version:1},{account_id:'2',x_user_id:'1900000000000000002',display_name:'Account B',username:'b',language:'en',eligible:true,status:'active',publish_approved:true,caption_template:'default B {name} {url}',config_version:2}];
 if(accountPage)accounts.push({...accounts[0],account_id:'99',x_user_id:'1999999999999999999',display_name:'Other owner',username:'other'});
 const materials=[{material_id:'101',material_name:'Video A',drama_name:'Drama A',language:'en',duration_seconds:20},{material_id:'102',material_name:'Video B',drama_name:'Drama B',language:'en',duration_seconds:25}];
 const response=(data,status=200)=>({ok:status<400,status,json:async()=>data,text:async()=>JSON.stringify(data)});let batchCount=0,failSubmit=false;
 const context={console,URL,URLSearchParams,Intl,Date,TextEncoder,TextDecoder,Uint8Array,ArrayBuffer,DataView,crypto:webcrypto,structuredClone:clone,Event:class{constructor(type){this.type=type;}},setTimeout:()=>1,clearTimeout:()=>{},sessionStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},location:{search:'',href:'',assign:v=>context.location.href=v},history:{replaceState:()=>{}},document:{body,createElement:tag=>node(tag),getElementById:id=>nodes.get(id)||null,querySelectorAll:()=>[]},addEventListener:(t,fn)=>events.set(t,fn),QuickNav:{render:async()=>{}},UiTopbar:{render:()=>{},handleAuthAction:()=>{}},fetch:async(url,options={})=>{
   calls.push({url,options:clone(options)});const data=options.body?JSON.parse(options.body):null;if(data)posts.push({url,data});
   if(url==='/api/ui/topbar')return response(auth);
   if(url==='/api/admin/x-accounts')return response({items:[{...accounts[0],id:'1',drama_language:'en'},{id:'99',x_user_id:'1999999999999999999',display_name:'Other owner',username:'other',status:'active'}]});
   if(url==='/api/x-video-publish/accounts')return response({items:accounts});
   if(url==='/api/x-video-publish/languages')return response({items:[{value:'en',label:'English'}]});
   if(url==='/api/x-video-publish/draft')return response({draft});
   if(url.startsWith('/api/x-video-publish/materials?'))return response({items:materials,next_cursor:''});
   if(url==='/api/x-video-publish/preflight'&&Object.values(data.material_schedules||{}).some(s=>s&&Date.parse(s)<=Date.now()))return response({message:'预约时间必须在未来'},400);
   if(url==='/api/x-video-publish/preflight')return response({preview_id:'preview-1',expires_at_utc:new Date(Date.now()+300000).toISOString(),items:data.pairs.map(p=>({...p,caption:p.caption_template,planned_at_utc:null,schedule_kind:'immediate'}))});
   if(url==='/api/x-video-publish/batches'&&data){batchCount++;if(failSubmit)throw new Error('network interrupted');return response({batch_id:'batch-1'});}
   if(url.startsWith('/api/x-video-publish/batches?'))return response({items:[]});
   if(url==='/api/x-video-publish/batches/batch-1')return response({batch:{batch_id:'batch-1',status:'queued',items:[]}});
   if(url==='/api/x-video-publish/operations/op-1')return response({batch_id:'batch-1'});
   throw new Error('Unexpected HTTP '+url);
  }};context.window=context;vm.createContext(context);
 vm.runInContext(read('x-video-account-settings.js'),context);vm.runInContext(read('vendor/xlsx.full.min.js'),context);vm.runInContext(read('x-excel-publish.js'),context);
 if(accountPage){const inline=[...read('x-account-list.html').matchAll(/<script>([\s\S]*?)<\/script>/g)].pop()[1];vm.runInContext(inline,context);}else vm.runInContext(read('x-video-publish.js'),context);
 await settle();
 const target=(dataset,checked=true)=>({dataset,checked,disabled:false,value:'',closest:()=>null});
 async function choose(){await nodes.get('xpChooseMaterials').click();await settle();await nodes.get('xpSearchMaterials').click();await settle();for(const m of materials)nodes.get('xpMaterialChoices').onchange({target:target({pick:m.material_id})});nodes.get('xpUseMaterials').click();}
 function candidate(id){nodes.get('xpCandidateAccounts').onchange({target:target({candidate:id})});}
 function pair(m,a,checked=true){nodes.get('xpPairRows').onchange({target:target({pairMaterial:m,pairAccount:a},checked)});}
 return {context,P:context.XVideoPublish,nodes,calls,posts,storage,choose,candidate,pair,materials,accounts,target,get batchCount(){return batchCount;},failSubmit:()=>failSubmit=true};
}
async function test(name,fn){try{await fn();results.push({name,pass:true});}catch(error){results.push({name,pass:false,error:error.stack});}}
(async()=>{
 await test('Excel publish opens and reopens from the accounts tab without submitting',async()=>{
  const x=await environment({admin:true,accountPage:false});
  const el=id=>x.nodes.get(id);
  el('xpMainTabs').onclick({target:{closest:()=>({dataset:{view:'accounts'}})},preventDefault(){}});
  await settle();
  const trigger=el(el('xpContent').innerHTML.match(/<button\b[^>]*\bid="([^"]+)"[^>]*>Excel 发布<\/button>/)[1]);
  for(let i=0;i<2;i++){
   await trigger.click();
   assert.equal(el('xpPageError').textContent,'');
   assert.equal(el('xpExcel').tagName,'DIALOG');
   assert.equal(typeof el('xpExcelExample').onclick,'function');
   assert.equal(el('xpExcelConfirm').disabled,true);
   await el('xpExcelValidate').click();
   assert.match(el('xpExcelError').textContent,/请选择 .xlsx 文件/);
   el('xpExcel').close();
  }
  assert.equal(x.posts.length,0);
 });
 await test('manual pasted caption replaces fixed link and localized title, can undo before preflight',async()=>{
  const x=await environment();await x.choose();x.candidate('1');x.pair('101','1');x.pair('102','1');
  const el=id=>x.nodes.get(id);
  const old='📺 全話はこちら：https://gy.g2flow.com/s/1234?src=old！\n【日本語】🎬 おすすめ：前の作品\n#話題';
  el('xpCaption').oninput({target:{value:old}});
  assert.equal(el('xpLinkWarning').hidden,false);
  assert.match(el('xpLinkWarning').innerHTML,/前の作品/);
  el('xpFixOne').click();
  assert.equal(el('xpCaption').value,'📺 全話はこちら：{url}！\n【日本語】🎬 おすすめ：{name}\n#話題');
  assert.match(el('xpXPreview').innerHTML,/Drama A/);
  assert.equal(x.posts.length,0);
  el('xpUndoFix').click();
  assert.equal(el('xpCaption').value,old);
  assert.equal(x.accounts[0].caption_template,'default A {name} {url}');
 });
 await test('manual review flags other pairs and re-preflights repairs with a new idempotency key',async()=>{
  const x=await environment();await x.choose();x.candidate('1');x.candidate('2');x.pair('101','1');x.pair('101','2');x.pair('102','1');
  const el=id=>x.nodes.get(id);
  const old='《A & B》 gy.g2flow.com/s2l/777.html #tag';
  el('xpCaption').oninput({target:{value:old}});
  el('xpCaptionPair').onchange({target:{value:'101::2'}});
  el('xpCaption').oninput({target:{value:'Drama B (https://ai.yingliangads.com/m/ABC-789)'}});
  el('xpCaptionPair').onchange({target:{value:'102::1'}});
  assert.match(el('xpLinkWarning').innerHTML,/其他配对.*2 条/);
  await el('xpReviewPublish').click();
  assert.match(el('xpConfirmSubmit').textContent,/保留固定链接/);
  assert.equal(x.batchCount,0);
  await el('xpReviewFix').click();
  const requests=x.posts.filter(p=>p.url.endsWith('/preflight')).map(p=>p.data);
  assert.equal(requests.length,2);
  assert.notEqual(requests[0].idempotency_key,requests[1].idempotency_key);
  assert.equal(requests[0].pairs[0].caption_template,old);
  assert.deepEqual(requests[1].pairs.map(p=>p.caption_template),['《{name}》 {url} #tag','{name} ({url})','default A {name} {url}']);
  assert.equal(x.batchCount,0);
 });
 await test('manual guard preserves unrelated URLs, placeholders, ambiguous text, and callback state',async()=>{
  const x=await environment();await x.choose();x.candidate('1');x.pair('101','1');x.pair('102','1');
  const el=id=>x.nodes.get(id),edit=value=>el('xpCaption').oninput({target:{value}});
  for (const v of ['{name} {desc} {url}','{{m_url}}','https://example.com/s/123','https://fake.gy.g2flow.com/s/23','https://gy.g2flow.com.evil.com/s/2','https://example.com/a?url=https://gy.g2flow.com/s/22']) {
   edit(v);assert.equal(el('xpLinkWarning').hidden,true,v);
  }
  edit('Drama ABC #Drama https://example.com/news https://gy.g2flow.com/s2l-tag/1234.html.');
  assert.match(el('xpLinkWarning').innerHTML,/未识别/);
  el('xpFixOne').click();
  assert.equal(el('xpCaption').value,'Drama ABC #Drama https://example.com/news {url}.');
  edit('Drama Name: <旧剧> #test\nhttps://t.co/EXample {{m_url}}');
  assert.doesNotMatch(el('xpLinkWarning').innerHTML,/<旧剧>/);
  el('xpFixOne').click();
  assert.equal(el('xpCaption').value,'Drama Name: {name} #test\n {{m_url}}');
  edit('《A》《B》 {url} https://gy.g2flow.com/s/43');
  el('xpFixOne').click();
  assert.equal(el('xpCaption').value,'《A》《B》 {url} ');
  edit('new text');
  assert.equal(el('xpLinkWarning').hidden,true);
  x.P.remember('batch',{idempotency_key:'pending',preview_id:'keep'});
  await el('xpReviewPublish').click();
  assert.equal(x.posts.length,0);
  assert.equal(x.P.pending('batch').preview_id,'keep');
 });
 await test('empty selection is blocked before preflight',async()=>{const x=await environment();await x.nodes.get('xpReviewPublish').click();assert.match(x.nodes.get('xpManualError').textContent,/至少选择/);assert.equal(x.posts.length,0);});
 await test('candidate selection never creates pairs and unassigned blocks submission',async()=>{const x=await environment();await x.choose();x.candidate('1');assert.match(x.nodes.get('xpFooterSummary').innerHTML,/帖子 <strong>0/);await x.nodes.get('xpReviewPublish').click();assert.match(x.nodes.get('xpManualError').textContent,/未分配/);});
 await test('A to two accounts plus B to one freezes exactly three independent captions',async()=>{const x=await environment();await x.choose();x.candidate('1');x.candidate('2');x.pair('101','1');x.pair('101','2');x.pair('102','1');x.nodes.get('xpCaption').oninput({target:{value:'Edited first'}});x.nodes.get('xpCaptionPair').onchange({target:{value:'101::2'}});x.nodes.get('xpCaption').oninput({target:{value:'Edited second'}});x.nodes.get('xpCaptionPair').onchange({target:{value:'101::1'}});assert.equal(x.nodes.get('xpCaption').value,'Edited first');await x.nodes.get('xpReviewPublish').click();const req=x.posts.find(x=>x.url.endsWith('/preflight')).data;assert.equal(req.pairs.length,3);assert.deepEqual(req.pairs.map(p=>p.caption_template),['Edited first','Edited second','default A {name} {url}']);assert.equal(new Set(req.pairs.map(p=>p.account_id)).size,2);});
 await test('pair cancellation updates statistics and preview selection',async()=>{const x=await environment();await x.choose();x.candidate('1');x.candidate('2');x.pair('101','1');x.pair('101','2');x.pair('102','1');x.pair('101','1',false);assert.match(x.nodes.get('xpFooterSummary').innerHTML,/帖子 <strong>2/);assert.doesNotMatch(x.nodes.get('xpCaptionPair').innerHTML,/value="101::1"/);});
 await test('per material Beijing time serializes UTC and overdue blocks submit',async()=>{const x=await environment();await x.choose();x.candidate('1');x.pair('101','1');x.pair('102','1');x.nodes.get('xpSelectedMaterials').oninput({target:{dataset:{materialTime:'101'},value:'2099-12-31T09:30'}});await x.nodes.get('xpReviewPublish').click();const req=x.posts.find(x=>x.url.endsWith('/preflight')).data;assert.equal(req.material_schedules['101'],'2099-12-31T01:30:00.000Z');assert.equal(req.material_schedules['102'],null);x.nodes.get('xpSelectedMaterials').oninput({target:{dataset:{materialTime:'101'},value:'2000-01-01T09:30'}});await x.nodes.get('xpReviewPublish').click();assert.match(x.nodes.get('xpManualError').textContent,/未来/);});
 await test('server draft persists explicit pairs without prototype state',async()=>{const x=await environment();await x.choose();x.candidate('1');x.pair('101','1');await x.nodes.get('xpSaveDraft').click();const saved=x.posts.find(x=>x.url.endsWith('/draft')).data.draft;assert.equal(saved.schema,1);assert.equal(saved.pairs.length,1);assert.equal(saved.materials.length,2);assert.equal(x.storage.size,0);const restored=await environment({draft:saved});assert.match(restored.nodes.get('xpFooterSummary').innerHTML,/帖子 <strong>1/);});
 await test('unknown submit persists exact operation and does not fabricate success',async()=>{const x=await environment();x.failSubmit();const body={idempotency_key:'op-1',preview_id:'preview-1',allow_repeat:false};await assert.rejects(()=>x.P.submit(body),/interrupted/);assert.deepEqual(clone(x.P.pending('batch')),body);assert.equal(x.batchCount,1);});
 await test('expired confirmation cannot create batch',async()=>{const x=await environment();x.P.confirm({preview_id:'p',expires_at_utc:'2000-01-01T00:00:00Z',items:[{material_id:'101',account_id:'1',schedule_kind:'immediate'}]},'op',()=>{});await x.nodes.get('xpConfirmSubmit').click();assert.equal(x.batchCount,0);assert.match(x.nodes.get('xpConfirmError').textContent,/过期/);});
 await test('strict Beijing date parser rejects rolled dates and timezone text',async()=>{const x=await environment();assert.ok(Number.isNaN(x.P.parseTime('2027-02-30T10:00')));assert.ok(Number.isNaN(x.P.parseTime('2027-01-01T10:00Z')));assert.equal(x.P.parseTime('2027-01-01T10:00'),Date.parse('2027-01-01T02:00:00Z'));});
 await test('real XLSX parses text long IDs, rejects formulas and unsafe numeric IDs',async()=>{const x=await environment(),X=x.context.XLSX;const sheet=X.utils.aoa_to_sheet([['账号 ID','素材 ID','发布文案','发布时间（北京时间）','加工方式'],['1900000000000000001','101','caption','',''],['1900000000000000002','102','caption','','原片'],[1900000000000000001,'103','caption','','原片']]);sheet.C3={t:'s',v:'caption',f:'"caption"'};const wb=X.utils.book_new();X.utils.book_append_sheet(wb,sheet,'发布');const parsed=x.P.parseWorkbook(X.write(wb,{type:'array',bookType:'xlsx'}));assert.equal(parsed.valid.length,1);assert.equal(parsed.valid[0].x_user_id,'1900000000000000001');assert.equal(parsed.skipped.length,2);assert.match(parsed.skipped[0].message,/公式/);assert.match(parsed.skipped[1].message,/舍入/);});
 await test('ordinary platform operator retains eight columns and enables other account actions',async()=>{const x=await environment({accountPage:true,admin:false}),html=x.nodes.get('accountRows').innerHTML;const rows=[...html.matchAll(/<tr>([\s\S]*?)<\/tr>/g)];assert.equal(rows.length,2,html);assert.equal((rows[0][1].match(/<td(?:\s|>)/g)||[]).length,8);assert.match(rows[0][1],/data-x-settings="1"  title/);assert.match(rows[1][1],/data-x-settings="99"  title/);assert.match(rows[1][1],/data-verify-id="99"/);x.nodes.get('searchInput').value='other';for(const fn of x.nodes.get('searchInput').handlers.get('input') || [])fn({});assert.match(x.nodes.get('accountRows').innerHTML,/Other owner/);assert.doesNotMatch(x.nodes.get('accountRows').innerHTML,/Account A/);});
 await test('Excel rejects over 200 rows, excess columns, invalid headers and empty workbooks',async()=>{const x=await environment(),X=x.context.XLSX,H=['账号 ID','素材 ID','发布文案','发布时间（北京时间）','加工方式'];const parse=rows=>{const wb=X.utils.book_new();X.utils.book_append_sheet(wb,X.utils.aoa_to_sheet(rows),'发布');return x.P.parseWorkbook(X.write(wb,{type:'array',bookType:'xlsx'}));};assert.throws(()=>parse([H,...Array.from({length:201},()=>['1900000000000000001','101','caption','',''])]),/200/);assert.throws(()=>parse([['wrong',...H.slice(1)],['1','101','caption','','']]),/表头/);assert.throws(()=>parse([H]),/没有数据/);const allInvalid=parse([H,['1900000000000000001','101','caption','','','extra']]);assert.equal(allInvalid.valid.length,0);assert.match(allInvalid.skipped[0].message,/五列/);assert.throws(()=>x.P.parseWorkbook(new ArrayBuffer(2*1024*1024+1)),/2 MiB/);});
 await test('Excel preserves seconds and normalizes Beijing time independently per row',async()=>{const x=await environment(),X=x.context.XLSX;const wb=X.utils.book_new();X.utils.book_append_sheet(wb,X.utils.aoa_to_sheet([['账号 ID','素材 ID','发布文案','发布时间（北京时间）','加工方式'],['1900000000000000001','101','','2099-12-31 09:30:45','随机加工'],['1900000000000000002','102','','','']]),'发布');const parsed=x.P.parseWorkbook(X.write(wb,{type:'array',bookType:'xlsx'}));assert.equal(parsed.valid.length,2);assert.equal(parsed.valid[0].scheduled_at_utc,'2099-12-31T01:30:45.000Z');assert.equal(parsed.valid[0].processing_mode,'random_overlay');assert.equal(parsed.valid[1].scheduled_at_utc,null);assert.equal(parsed.valid[1].caption_template,'');});
 const report={scope:'Offline shipped-script/mock-HTTP integration; no browser or real business requests.',passed:results.filter(r=>r.pass).length,total:results.length,results};console.log(JSON.stringify(report,null,2));if(report.passed!==report.total)process.exitCode=1;
})();
