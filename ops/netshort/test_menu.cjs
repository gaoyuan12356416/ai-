// Validate the two independent NetShort grants against the deployment's actual merged menu.
const fs=require("node:fs"), assert=require("node:assert/strict"), vm=require("node:vm");
const window={location:new URL("https://nav.test/netshort-library.html")};
const nav=JSON.parse(fs.readFileSync(process.argv[3],"utf8"));
vm.runInNewContext(fs.readFileSync(process.argv[2],"utf8"),{
  window,location:window.location,URL,document:{createElement:()=>({}),head:{appendChild(){}}},
  localStorage:{setItem(){}},fetch:async path=>{assert.equal(path,"/navigation.json");return {ok:true,json:async()=>nav}}
});
const editor=window.QuickNav.editor;
(async()=>{
  const catalog=await editor.catalog({authenticated:true,user:{is_admin:true}});
  const saved={groups:catalog.map(g=>({key:g.key,label:g.label,items:g.items.filter(i=>!i.key.startsWith("netshort")).map(i=>({key:i.key}))}))};
  const merged=editor.mergeLayout(catalog,saved);
  for (const [k,group] of [["netshortLibrary","partner_libraries"],["netshortReport","social_reports"]]) {
    assert.equal(merged.groups.find(g=>g.key===group).items.at(-1).key,k);
  }
  for (const library of [true,false]) for (const report of [true,false]) {
    const el={classList:{add(){}},querySelectorAll:()=>[],querySelector:()=>null};
    const permissions={netshort_library:library,netshort_report:report};
    editor.preview(el,{authenticated:true,user:{permissions}},merged);
    assert.equal(el.innerHTML.includes('data-quick-nav-key="netshortLibrary"'),library);
    assert.equal(el.innerHTML.includes('data-quick-nav-key="netshortReport"'),report);
  }
  console.log("PASS independent library/report grants and saved sidebar placement");
})().catch(e=>{console.error(e);process.exitCode=1});
