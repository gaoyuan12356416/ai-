/* Local fixture only. Serve static/ at 18964; playwright-cli run-code --filename. */
async (page) => {
  await page.goto('about:blank');
  await page.unrouteAll({behavior:'wait'});
  const origin='http://127.0.0.1:18964';
  const ids=[1,2,3].map(n=>'at_'+String(n).repeat(32));
  const tasks=ids.map((id,i)=>({id,name:['DramaWave 自动成片','Mobo 自动成片','本地上传成片'][i],
    status:'completed',created_at:123,version:1,output:{preview_url:'/fake-media/'+id,download_url:'/fake-media/'+id,
    metadata:{width:720,height:1280,duration_ms:15000}},material_upload:i<2?
    {state:'ready',product:['dramawave','moboreels'][i],material_id:String(90001+i),error:''}:
    {state:'needs_binding',material_id:'',product:'',error:'请补选成片所属产品和剧目后入库'}}));
  const errors=[],posts=[];
  let bound=false;
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/quick-nav.js*',r=>r.fulfill({contentType:'text/javascript',body:'window.QuickNav={render:async()=>{}}'}));
  await page.route('**/ui-topbar.js',r=>r.fulfill({contentType:'text/javascript',body:'window.UiTopbar={render:()=>({})}'}));
  await page.route('**/fake-media/**',r=>r.fulfill({status:204,body:''}));
  await page.route('**/api/**',async r=>{
    const req=r.request(),url=new URL(req.url()),path=url.pathname.replace('/api/ai-video-editing','');
    const reply=data=>r.fulfill({json:data});
    if(path==='/api/ui/topbar')return reply({authenticated:true,tenant_key:'test',user_id:'u'});
    if(path==='/studio/capabilities')return reply({});
    if(path==='/tasks')return reply({items:tasks});
    if(path==='/catalog/dramas')return reply({items:[{name:'Mobo fixture',language:'en',id:'902',key:'verified-key'}]});
    if(path==='/material-source/tasks/'+ids[2]+'/finalize'){
      posts.push(req.postDataJSON());bound=true;
      tasks[2].material_upload={state:'ready',product:'moboreels',material_id:'90003',error:''};
    }
    if(path.startsWith('/material-source/tasks/'+ids[2]))return reply({item:{task_id:ids[2],version:1,
      width:720,height:1280,duration_ms:15000,state:bound?'ready':'draft',error:'',material_id:bound?'90003':'',
      drama:bound?{product:'moboreels',source_key:'verified-key',title:'Mobo fixture'}:null}});
    if(path==='/studio/sessions')return reply({items:[]});
    return r.fulfill({status:404,json:{error:'unexpected '+path}});
  });
  await page.goto(origin+'/video-editing-ai.html');
  await page.locator('#workspace').waitFor({state:'visible'});
  await page.getByRole('button',{name:'我的作品',exact:true}).first().click();
  await page.getByText('已入库 · Drama-社媒专用素材 · 素材 ID 90001',{exact:true}).waitFor();
  await page.getByText('已入库 · 社媒moboreel · 素材 ID 90002',{exact:true}).waitFor();
  if(posts.length)throw Error('Listing submitted a material');
  await page.getByRole('button',{name:'选择剧目入库',exact:true}).click();
  const dialog=page.getByRole('dialog',{name:'自定义素材库',exact:true});
  await dialog.getByRole('combobox',{name:'素材产品',exact:true}).selectOption('moboreels');
  await dialog.getByRole('textbox',{name:'关联原剧',exact:true}).fill('Mobo');
  await dialog.getByRole('button',{name:'查找剧目',exact:true}).click();
  await dialog.getByRole('combobox',{name:'剧目和语言',exact:true}).selectOption('verified-key');
  await dialog.getByRole('button',{name:'确认归属并入库',exact:true}).click();
  await dialog.getByText('已入库 · Mobo fixture · 社媒moboreel · 素材 ID 90003',{exact:true}).waitFor();
  await dialog.getByRole('button',{name:'关闭',exact:true}).click();
  await page.getByText('已入库 · 社媒moboreel · 素材 ID 90003',{exact:true}).waitFor();
  if(posts.length!==1 || posts[0].product!=='moboreels' || posts[0].key!=='verified-key')throw Error('Wrong intake request');
  await page.setViewportSize({width:1280,height:900});
  await page.screenshot({path:'output/playwright/auto-material-works.png',fullPage:true});
  if(errors.length)throw Error(errors.join('\n'));
  return {works:tasks.length,posts:posts.length,errors};
}
