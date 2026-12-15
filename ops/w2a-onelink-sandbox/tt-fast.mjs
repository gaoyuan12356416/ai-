import {createHash} from 'node:crypto';
import {Script,runInNewContext} from 'node:vm';
import {fastEntry} from './tt-fast-browser.mjs';
import {pinnedRoute} from './tt-pinned.mjs';

export const hash=(s,format='hex')=>createHash('sha256').update(s).digest(format);
export function check(value,why){if(!value)throw Error(why);}
export function once(s,from,to){
  check(s.split(from).length===2,'Check pinned page: '+from.slice(0,52));
  return s.replace(from,()=>to);
}
function between(text,a,b){
  const i=text.indexOf(a),j=text.indexOf(b,i+1);
  check(i>=0 && i<j,'Check pinned guard');
  return text.slice(i,j);
}

// Inline the exact versioned TT validator, without its unrelated UI/locales.
export function guardSource(guard){
  check(hash(guard)==='b6278f6fbcff38bd06ce1fcff4e848010a6ce126392e4f3cc8c4a1ca1b919a39','Unknown TT guard');
  return '(()=>{\n'+between(guard,'  const TARGET_ORIGIN','  const FEATURED_COVER_HOSTS')+
    between(guard,'  function normalizeQuery(','  function normalizeOrigin(')+
    between(guard,'  function normalizeSafeToken(','  function isSafeFeaturedCover(')+
    'return normalizeCodeResolvePayload;\n})()';
}

export function publicCard(guard,payload,code,cid,poster){
  const validate=runInNewContext(guardSource(guard),{URL});
  const item=validate(payload,code,'Search');
  check(/^[A-Z0-9]{4}$/.test(code) && payload.item.code===code && item.content_id===cid &&
    item.title && item.cover_url && /^\/tt-discovery-assets\/tt-fast\/[0-9a-f]{16}\/[A-Z0-9]{4}\.webp$/.test(poster),'Invalid fixture');
  return {code,poster,content_id:cid,title:item.title,language:item.language,description:item.description,
    cover_url:item.cover_url};
}

export function bundle(source,guard){
  let s=once(source,'createTTDetails({$,page,copy,config,track,node,observePosters,rankedCard,changeLanguage,\n                          outbound',
    'createTTDetails({$,page,copy,config,track,node,observePosters,rankedCard,changeLanguage,fast,invalidate,\n                          outbound');
  s=once(s,'if (modern) detail=createTTDetails({$,page,copy,config,track,node,observePosters,rankedCard,changeLanguage,',
    'if (modern) detail=createTTDetails({$,page,copy,config,track,node,observePosters,rankedCard,changeLanguage,fast,\n    invalidate:()=>{serial++;pickRequest?.abort();selection=null;},');
  s=once(s,'  const entryParams=new URLSearchParams(location.search);',[
    '  const entryParams=new URLSearchParams(location.search);',
    fastEntry.toString(),
    pinnedRoute.toString(),
    '  const fast=fastEntry($,page,entryParams,copy,settings.source,pinnedRoute);',
    '  const validateTT='+guardSource(guard)+';'
  ].join('\n'));
  s=once(s,between(s,'  function bridge() {','    if (expected && item.content_id!==expected)'),[
    '  async function resolve(q, source, signal, expected, initial) {',
    '    const payload=await fast.lookup(q,source,signal,initial);',
    "    if(initial && initial.code===q && payload.item?.code!==q)throw Error('Code changed');",
    '    const item=validateTT(payload,q,source);',''
  ].join('\n'));
  s=once(s,'navigator.userAgent,page.viewer,Date.now()','navigator.userAgent,fast.viewer,Date.now()');
  s=once(s,"? ip : '', sub4:ua","? ip : undefined, sub4:ua");
  s=once(s,"    $('movieLink').href=item.target_url;","    fast.link(item);");
  s=once(s,'    if(item.cover_url)cover.src=item.cover_url;else cover.removeAttribute(\'src\');',[
    '    const local=fast.card;',
    '    if(local && local.content_id===item.content_id && local.cover_url===item.cover_url){',
    '      const oldError=cover.onerror;',
    '      cover.onerror=()=>{',
    '        cover.onerror=()=>{cover.onerror=oldError;cover.src=item.cover_url;};',
    '        cover.src=local.poster;',
    '      };',
    "      cover.fetchPriority='high';cover.src=local.poster.slice(0,-4)+'avif';",
    "    } else if(item.cover_url)cover.src=item.cover_url;else cover.removeAttribute('src');"
  ].join('\n'));
  s=once(s,'  function back() {\n    if(!opened)return;',[
    '  function finish(item,event){',
    "    if(!opened || current?.item.content_id!==item.content_id)throw Error('Stale preview');",
    '    current.item=item;current.event=event;',
    '    fast.link(item);',
    '  }',
    '  function back(failed=false) {',
    '    if(!opened)return;',
    '    if(!failed && !current.item.target_url)invalidate();',
    '    fast.link(null);'
  ].join('\n'));
  s=once(s,'return {show,back,results,warm:episode.warm};','return {show,back,finish,results,warm:episode.warm};');
  s=once(s,'    detail.warm(q);\n    try {\n      const item=await resolve(q,source,task.controller.signal,expected);',[
    '    const initial=fast.take(q,source), instant=initial && fast.cached && !initial.routes;',
    '    try {',
    '      const request=resolve(q,source,task.controller.signal,initial?.content_id||expected,initial);',
    '      if(instant){',
    '        fast.link(initial);',
    "        detail.show(initial,{...fields,cid:initial.content_id,mode:'code_exact'});",
    '      } else detail.warm(q);',
    '      const item=await request;'
  ].join('\n'));
  s=once(s,"        $('watch').href=item.target_url;\n        detail.show(item,event);",[
    '        if(instant)detail.finish(item,event);',
    '        else {fast.link(item);detail.show(item,event);}',
    '        // Some older webviews omit navigation response metrics. Enrich only',
    '        // the matching active view. Never wait or change a click in progress.',
    '        if(initial?.routes && !fast.viewer){',
    '          const refresh=lookupRequest();',
    '          resolve(q,source,refresh.controller.signal,item.content_id).then(updated=>{',
    '            if(token===serial && task.controller===pickRequest && selection===event)',
    '              detail.finish(updated,event);',
    '          }).catch(()=>{}).finally(refresh.stop);',
    '        }'
  ].join('\n'));
  s=once(s,'      return true;\n    } finally {task.stop();}',[
    '      return true;',
    '    } catch(error){',
    '      if(instant && token===serial && task.controller===pickRequest)detail.back(true);',
    '      throw error;',
    '    } finally {task.stop();}'
  ].join('\n'));
  s=once(s,"  track('page_ready');",[
    "  $('home').hidden=false;",
    "  observePosters(document.querySelector('.banner'));",
    "  track('page_ready');"
  ].join('\n'));
  s=once(s,'    playerScript().then(Hls=>{',[
    '    const lib=playerScript();',
    '    // Preload only after the page is interactive. Avoid serial playlist RTTs.',
    "    for(const file of ['master.m3u8','360/stream.m3u8','360/s0000.ts']){",
    "      const link=document.createElement('link');",
    "      link.rel='preload';link.as='fetch';link.crossOrigin='anonymous';",
    "      link.fetchPriority='low';link.href=s.path+file;",
    '      document.head.append(link);',
    "      s.ac.signal.addEventListener('abort',()=>link.remove(),{once:true});",
    '    }',
    '    lib.then(Hls=>{'
  ].join('\n'));
  s=once(s,"    observePosters(others);",[
    "    for(const img of others.querySelectorAll('img'))img.fetchPriority='low';",
    '    if(!full)observePosters(others);',
    '    else {',
    '      const list=others.firstElementChild;',
    '      const loadOthers=()=>{',
    "        window.removeEventListener('scroll',loadOthers);",
    '        clearTimeout(delay);',
    '        if(opened && list===others.firstElementChild)observePosters(others);',
    '      };',
    '      const delay=setTimeout(loadOthers,1200);',
    "      window.addEventListener('scroll',loadOthers,{once:true,passive:true});",
    '    }'
  ].join('\n'));
  check(!/<\/script|<!--|__TT_PREVIEW_IP__|\/tt-landing\/event|\/ads\/lk|sendBeacon|ttq\(|fbq\(/i.test(s),'Unsafe inline bundle');
  new Script(s);
  return s;
}

function escaped(data){
  return JSON.stringify(data).replace(/</g,'\\u003c').replace(/>/g,'\\u003e').replace(/&/g,'\\u0026');
}
export function render(html,js,key,card=null,cached=false){
  check(/^dw-[a-z0-9]{8}$/.test(key) && (!cached || card),'Invalid mode');
  const script='<script defer fetchpriority="high" src="/'+key+'/tt-b.js"></script>';
  let s=once(html,script,'');
  check(!s.includes('<!--#') && s.includes('data-arm="b"'),'Unexpected source HTML');
  let data='';
  if(card){
    const {code,poster}=card;
    const hint=s.match(/<link rel="preload" as="image" [^>]+>/)?.[0];
    check(hint && /^[A-Z0-9]{4}$/.test(code),'Unknown preload or code');
    s=once(s,hint,'<link rel="preload" as="image" type="image/avif" href="'+poster.slice(0,-4)+'avif" fetchpriority="high">');
    s=once(s,'<section id="home">','<section id="home" hidden>');
    // Avoid downloading the banner and two sets of home posters on a direct visit.
    s=s.replace(/<(source|img) [^>]+>/g,tag=>tag.replace(/ (srcset|src)="(?!data:)/g,' data-$1="'));
    data='<script type="application/json" id="pilotSeed">'+escaped(card)+'</script>';
    if(cached) {
      s=once(s,'data-viewer="__TT_PREVIEW_IP__"','data-lookup="/'+key+'/tt-lookup"');
      s=once(s,'</style>','.goOut[aria-busy="true"]{opacity:.76;cursor:wait;pointer-events:none}</style>');
    } else {
      // No user-supplied text enters an SSI directive or executable script.
      // The resolver result is HTML entity encoded, then read via textContent.
      data+='<div hidden id="pilotLive"><!--# include virtual="/'+key+'/tt-lookup?query='+code+
        '&source=Search" set="pilot_payload" wait="yes" --><!--# echo var="pilot_payload" encoding="entity" --></div>';
    }
  }
  if(cached)check(!/data-viewer|__TT_|data-visit=|target_url|<!--#/.test(s+data),'Private data in shared HTML');
  return once(s,'</body>',data+'<script>'+js+'</script></body>');
}
