<!doctype html>
<html lang="zh-Hans">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow,noarchive">
<meta name="referrer" content="no-referrer">
<meta name="theme-color" content="#131416">
<title>MoboReels · 短剧放映室</title>
<style>
:root{color-scheme:dark;--bg:#131416;--ink:#f5f2ea;--hint:#a7a7ab;--dim:#747477;--rule:#313234;--key:#ff8f74;--gold:#ffd293;--h:clamp(536px,calc(100dvh - 156px),820px)}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.6 "Segoe UI","PingFang SC","Microsoft YaHei",system-ui,sans-serif;-webkit-font-smoothing:antialiased}
#shell{max-width:1510px;margin:auto;padding:0 clamp(26px,4vw,70px)}
button,a,select{cursor:pointer;transition:background .15s,color .15s,border-color .15s}
button,input,select,a{font:inherit;color:inherit}
button,input,select{background:transparent;border:0;padding:0}
button:focus-visible,a:focus-visible,input:focus-visible,select:focus-visible{outline:2px solid var(--key);outline-offset:3px}
button:disabled{opacity:.45;cursor:default}
button:hover:not(:disabled),a:hover{color:var(--key)}
a{text-decoration:none} [hidden]{display:none!important}
.mono,time{font-family:"SFMono-Regular",Consolas,"Liberation Mono",monospace;font-variant-numeric:tabular-nums}
header{display:flex;align-items:center;gap:18px;height:83px}
.brand{display:flex;align-items:center;gap:9px;font:750 21px/1.2 Arial,sans-serif;letter-spacing:-.9px}
.logo{background:var(--key);width:27px;height:25px;border-radius:7px;display:grid;place-items:center;transform:skew(-8deg)}
.logo:after{content:"";border:6px solid transparent;border-left:10px solid #151618;transform:translateX(4px)}
.head{border-left:1px solid #49494a;padding-left:18px;font-size:14px;letter-spacing:1.5px;color:#d5d3cd}
header small{margin-left:auto;letter-spacing:1.5px;color:var(--hint)}
main{display:grid;grid-template-columns:calc(var(--h)*.5625) minmax(265px,1fr) clamp(324px,30vw,430px);gap:clamp(22px,3.1vw,56px)}
.stage{position:relative;aspect-ratio:9/16;width:100%;align-self:start;border-radius:15px;background:#090a0c;overflow:hidden;box-shadow:0 18px 48px #0003}
video{height:100%;width:100%;object-fit:contain;display:block}
#start{position:absolute;left:50%;top:48%;transform:translate(-50%,-50%);display:grid;place-items:center;border-radius:50%;width:70px;height:70px;background:#16171bb5;backdrop-filter:blur(10px);border:1px solid #fffd;box-shadow:0 5px 18px #18161538}
#start:before{content:"";border:12px solid transparent;border-left:19px solid currentColor;transform:translateX(8px)}
#start:hover{background:#16171bea;color:white}
.focus{min-width:0;display:flex;flex-direction:column;justify-content:center;height:var(--h);overflow-y:auto;scrollbar-width:thin}
.hero{margin-block:auto}
.label{display:flex;align-items:center;gap:12px;letter-spacing:1.3px;font-weight:600;font-size:13px;color:var(--key)}
.label span+span:before{content:"·";padding-right:10px;color:var(--dim)}
h1{margin:20px 0 14px;font-weight:650;letter-spacing:-.6px;font-size:clamp(26px,2.5vw,41px);line-height:1.38;text-wrap:balance;word-break:normal}
#original{color:#c1c0bc;line-height:1.45;font-size:clamp(16px,1.4vw,21px);max-width:32ch;overflow-wrap:anywhere}
.actions{margin-top:29px;display:flex;align-items:center;gap:21px;font-size:14px}
#direct{background:var(--ink);color:#191b1e;border-radius:8px;padding:10px 16px;white-space:nowrap;font-weight:600}
#direct:hover{background:var(--key)}
#copy{text-decoration:underline;text-underline-offset:5px;text-decoration-color:#777}
#status{color:var(--key);font-size:12px;margin-top:8px;overflow-wrap:anywhere}
#status:empty{display:none}
.controls{display:flex;align-items:center;justify-content:space-between;color:#d4d2ce;padding-top:20px;border-top:1px solid var(--rule);margin-top:23px}
.controls span{font-size:12px;color:var(--hint);letter-spacing:1px}
aside{display:flex;flex-direction:column;min-width:0;height:var(--h);border-left:1px solid var(--rule);padding-left:clamp(20px,2.3vw,40px)}
.catalogHead{display:flex;align-items:center;justify-content:space-between;gap:12px}
h2{font-size:18px;margin:0;font-weight:600;letter-spacing:1px;white-space:nowrap}
#count{font-size:14px;font-weight:400;color:var(--hint);padding-left:3px}
.find{display:flex;align-items:center;gap:7px;padding:5px 9px;border-radius:7px;background:#222326;min-width:0;width:55%;max-width:198px;color:var(--hint)}
.find input{width:100%;min-width:0;color:var(--ink);font-size:13px}
.find input::placeholder{color:#a7a8ab}
#langs{display:flex;gap:6px;flex-wrap:wrap;margin:16px 0 11px}
#langs button{font-size:13px;padding:5px 10px;background:#252629;border-radius:30px;line-height:1.5;color:#ced0d3}
#langs [aria-pressed=true],#langs button:hover{background:var(--ink);color:#17191b}
#rail{margin-top:4px;padding-right:6px;overflow:auto;scrollbar-width:thin;scrollbar-color:#494b4f transparent;overscroll-behavior:contain}
.item{position:relative;display:flex;align-items:center;gap:13px;text-align:left;width:100%;line-height:1.45;border-radius:9px;padding:10px;margin-bottom:3px}
.item[aria-current=true]{background:#302724;color:var(--key)}
.item[aria-current=true]:before{position:absolute;left:0;width:3px;top:22%;bottom:22%;content:"";background:var(--key);border-radius:4px}
.item:hover{background:#222326}
.item img{display:block;flex:none;width:49px;height:68px;object-fit:cover;object-position:50% 26%;border-radius:6px;background:#28292a}
.info{min-width:0;flex:1}
.info strong,.info small,.meta{display:block}
.info strong{font-size:14px;font-weight:550;margin:3px 0;line-height:1.4}
.info small{font-size:12px;color:var(--hint);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.meta{display:flex;gap:9px;font-size:11.5px;color:var(--hint);line-height:1.4;align-items:baseline}
.meta i{font-style:normal;margin-left:auto;color:var(--gold)}
.item[aria-current=true] .meta{color:var(--key)}
footer{display:flex;justify-content:space-between;align-items:center;margin:25px 0 20px;gap:16px;color:var(--hint);font-size:12px}
footer .mono{letter-spacing:1px}
.empty{padding:20px 6px;color:var(--hint)}
#record p{margin:11px 0}
#record{margin-top:18px;border-top:1px solid var(--rule);font-size:13px;color:#d2d1cf;line-height:1.65}
#record b{font-size:15px;color:var(--gold)}
#record small{display:block;color:var(--hint);line-height:1.75;font-size:12px}
#record .ids{margin-top:9px;overflow-wrap:anywhere}
#record details{margin-top:9px;color:#c0c0c1}
#record summary{cursor:pointer}
#record a{text-decoration:underline}
#options{display:flex;align-items:center;justify-content:space-between;font-size:12px;color:var(--hint);margin:0 3px 9px}
#options select{background:#222326;border-radius:6px;padding:4px 5px;color:var(--ink)}
body.private h1{font-size:clamp(23px,2vw,32px);margin:12px 0 8px}
body.private #original{font-size:16px}
body.private .actions{margin-top:14px}
body.private .controls{margin-top:16px;padding-top:12px}
@media(min-width:1051px) and (max-width:1220px){:root{--h:clamp(515px, min(calc(100dvh - 156px),56vw),690px)}#shell{padding:0 28px}main{gap:24px}aside{padding-left:18px}}
@media(max-width:1050px){
 :root{--h:clamp(510px,calc(100dvh - 138px),740px)}
 main{grid-template-columns:calc(var(--h)*.5625) minmax(0,1fr);gap:23px 36px}
 aside{grid-column:1/-1;height:auto;border:0;padding:24px 0 0;border-top:1px solid var(--rule)}
 #rail{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 10px;overflow:visible;padding:0}
 .item{margin-bottom:3px}
 h1{font-size:32px}
}
@media(max-width:740px){
 #shell{padding:0 17px}header{height:60px;gap:12px}
 .brand{font-size:18px}.logo{width:24px;height:22px}.head{font-size:12px;padding-left:12px;letter-spacing:.5px}
 header small{display:none}
 main{display:flex;flex-direction:column;gap:17px}
 .stage{width:min(100%, max(244px,34dvh));align-self:center;border-radius:12px}
 #start{width:56px;height:56px}
 .focus{width:100%;height:auto;overflow:visible}
 .label{font-size:12px;gap:10px}
 h1,body.private h1{font-size:22px;margin:5px 0 4px;letter-spacing:0;text-wrap:pretty}
 #original,body.private #original{font-size:14px;max-width:none}
 .actions,body.private .actions{margin-top:14px;font-size:13px}
 #direct{padding:8px 12px}
 .controls,body.private .controls{margin-top:14px;padding-top:12px}
 #record{margin-top:14px}
 aside{padding-top:16px}
 #langs{margin:12px 0 9px;gap:5px}
 #langs button{font-size:12.5px;padding:5px 10px}
 #rail{grid-template-columns:1fr}
 footer{flex-wrap:wrap;gap:7px}
 .item{gap:12px}
}
</style>
</head>
<body>
<div id="shell">
<header><div class="brand"><span class="logo"></span>MoboReels</div><div class="head">短剧放映室</div><small class="mono">%%BANNER%%</small></header>
<main>
 <div class="stage" id="stage">
  <video id="film" controls playsinline preload="metadata" aria-label="短剧视频"></video>
  <button id="start" aria-label="播放本片" title="播放本片"></button>
 </div>
 <section class="focus">
  <div class="hero">
   <div class="label"><span class="mono" id="num"></span><span id="lang"></span><span id="dur" class="mono"></span></div>
   <h1 id="headline"></h1><div id="original"></div>
   <div class="actions"><a id="direct" href="#" rel="noreferrer" target="_blank">打开 MP4 ↗</a><button id="copy">复制本片链接</button></div>
   <div id="status" role="status"></div>
   <div id="record" hidden></div>
  </div>
  <nav class="controls" aria-label="切换成片"><button id="prev">← 上一条</button><span class="mono" id="position"></span><button id="next">下一条 →</button></nav>
 </section>
 <aside>
  <div class="catalogHead"><h2>选片 <span class="mono" id="count"></span></h2>
  <label class="find">
   <svg width="18" height="17" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><circle cx="8.5" cy="8.5" r="6"/><path d="M13 13 L18 18"/></svg>
   <input id="q" type="search" placeholder="片号或剧名" aria-label="搜索片号或剧名" autocomplete="off">
  </label></div>
  <div id="langs" aria-label="按字幕语种筛选"></div>
  <div id="options" hidden><label for="order">排序</label><select id="order"><option value="i">片号</option><option value="score">剪辑评分</option><option value="recent">原剧版本近 7 天收入</option><option value="rev">原剧版本近 30 天收入</option></select></div>
  <div id="rail"></div>
 </aside>
</main>
<footer><div id="note">按语种选片</div><div class="mono">1080 × 1920 &nbsp; / &nbsp; 25 FPS &nbsp; / &nbsp; H.264</div></footer>
</div>
<script>
const data=%%ROWS%%;
const share=location.href.split('#')[0], $=id=>document.getElementById(id), vid=$('film'), rail=$('rail');
const names={all:'全部',...%%LANG%%};
let lang='all', current, filtered=[], clearMsg;
function create(tag,cls,text){
 const el=document.createElement(tag);if(cls)el.className=cls;if(text!=null)el.textContent=text;return el;
}
for(let [k,v] of Object.entries(names)){
 const btn=create('button','',v);btn.dataset.kind=k;
 btn.title=v+' · '+data.filter(a=>k==='all'||a.lang===k).length+' 条';
 btn.onclick=()=>{lang=k;filter();};$('langs').append(btn);
}
function notify(msg,persistent=false){
 clearTimeout(clearMsg);$('status').textContent=msg;if(!persistent)clearMsg=setTimeout(()=>$('status').textContent='',2700);
}
function renderList(){
 rail.replaceChildren();
 for(let b of $('langs').children)b.setAttribute('aria-pressed',b.dataset.kind===lang);
 $('count').textContent=filtered.length;
 for(let a of filtered){
  const el=create('button','item');el.dataset.i=a.i;
  el.setAttribute('aria-current',a===current);
  const img=create('img');img.src=a.poster;img.alt='';
  const info=create('span','info'),meta=create('span','meta');
  meta.append(create('span','mono','#'+a.i),create('span','',names[a.lang]),create('time','',a.dur));
  info.append(meta,create('strong','',a.line),create('small','',a.title));
  el.append(img,info);el.onclick=()=>choose(a,true);rail.append(el);
 }
 if(!filtered.length){
  const reset=create('button','empty','没有匹配的成片，点此重置');
  reset.onclick=()=>{lang='all';$('q').value='';filter()};rail.append(reset);
 }
 position();
}
function position(){
 const i=filtered.indexOf(current);
 $('position').textContent=i<0?'—':(i+1)+' / '+filtered.length;
 $('prev').disabled=$('next').disabled=filtered.length<2;
 for(let el of rail.querySelectorAll('.item'))el.setAttribute('aria-current',current.i===el.dataset.i);
 if(matchMedia('(min-width:1051px)').matches){
  const active=rail.querySelector('[aria-current=true]');
  if(active){
   const row=active.getBoundingClientRect(),region=rail.getBoundingClientRect();
   if(row.bottom>region.bottom||row.top<region.top)rail.scrollTop+=row.top-region.top-12;
  }
 }
}
function filter(){
 let q=$('q').value.trim().toLowerCase().replace(/^#/,'');
 filtered=data.filter(a=>(lang==='all'||a.lang===lang)&&[a.i,a.title,a.line,a.aid,a.rid,a.sid].join(' ').toLowerCase().includes(q));
 const field=$('order').value;

 if(filtered.length&&!filtered.includes(current))choose(filtered[0],false);renderList();
}
function launch(){vid.play().catch(e=>{if(e.name!=='AbortError')notify('请点播放器或打开 MP4播放。',true)});}
function choose(a,go=false){
 if(!a)return;
 if(current!==a){
  const resume=go&&!vid.paused;
  vid.pause();current=a;notify('');
  $('num').textContent='№ '+a.i;$('lang').textContent=names[a.lang];$('dur').textContent=a.dur;
  $('headline').textContent=a.line;$('original').textContent=a.title;$('original').lang=a.lang;
  $('direct').href=a.url;$('start').hidden=false;vid.poster=a.poster;vid.src=a.url;vid.load();vid.setAttribute('aria-label',a.title);
  document.title=a.i+' · '+a.title+' | MoboReels';

  document.querySelector('.focus').scrollTop=0;
  if(location.hash!=='#'+a.i){try{history.replaceState(null,'','#'+a.i)}catch(e){location.hash=a.i}}
  if(resume)launch();
 }
 position();
 if(go&&matchMedia('(max-width:1050px)').matches)window.scrollTo(0,0);
}
function step(n){if(filtered.length)choose(filtered[(filtered.indexOf(current)+n+filtered.length)%filtered.length],true)}
function boot(){
 const h=location.hash.slice(1);
 const a=data.find(x=>+x.i===Number(h))||data[0];
 lang='all';$('q').value='';filtered=[...data];choose(a);filter()
}
$('q').oninput=filter;
$('q').onkeydown=e=>{if(e.key==='Enter'&&filtered.length){$('q').blur();choose(filtered[0],true)}};
$('order').onchange=filter;
$('start').onclick=launch;
vid.addEventListener('play',()=>{$('start').hidden=true;notify('')});
vid.addEventListener('error',()=>notify('视频加载失败，可点「打开 MP4」重试。',true));
$('prev').onclick=()=>step(-1);$('next').onclick=()=>step(1);
$('copy').onclick=async()=>{
 const url=share+'#'+current.i;
 try{await navigator.clipboard.writeText(url);notify('已复制第 '+current.i+' 条的看片链接。')}
 catch(e){window.prompt('请复制链接',url)}
};
addEventListener('hashchange',boot);
boot();
</script>
</body>
</html>
