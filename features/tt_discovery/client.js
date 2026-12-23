(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const page = document.documentElement.dataset;
  const config = JSON.parse($('copy').textContent);
  const clip = page.arm === 'b' && !!config.ttClip;
  const modern = !clip && (page.arm === 'b' || page.arm === 'c');
  const params = new URLSearchParams(location.search);
  const copy = modern ? {...config.strings[page.initialLocale]} : config;
  const visit = /^[a-f0-9]{32}$/.test(page.visit) ? page.visit : '';
  let detail;
  const input = $('q'), suggest = $('suggest'), feedback = $('feedback'), feed = $('feed');
  const api = '/api/public/tt-discovery/';
  const entry = location.pathname;
  let serial = 0, debounce, searchRequest, pickRequest, bridgePromise, composing = false;
  let found = null, selection = null, resultsPage = 0;
  let feedPage = 1, hasMore = page.more === '1', loadingFeed = false, feedFailed = false;
  const seen = new Set(Array.from(feed.children, el => el.dataset.series));

  function track(event, fields = {}) {
    if (entry !== '/tt' && entry !== '/tt-code') return;
    const p = new URLSearchParams({event, entry, ui: page.initialLocale, ...fields});
    if (event!=='continue' && event!=='featured_open' && !event.startsWith('nav_')) p.delete('tl');
    if (visit) p.set('visit',visit);
    const account = new URLSearchParams(location.search).get('af_adset_id') || '';
    if (/^@?[A-Za-z0-9_.-]{1,48}$/.test(account)) p.set('account', account);
    const url = '/api/public/tt-landing/event?' + p;
    try {
      if (!navigator.sendBeacon || !navigator.sendBeacon(url))
        fetch(url, {method:'POST', keepalive:true, credentials:'omit'}).catch(() => {});
    } catch (_) {}
  }
  // Mobile WebViews can keep a link in the foreground, suspend this page or
  // restore it from the back-forward cache. None of these proves a destination load.
  let pendingExit=null, exitTimer;
  function startExit(fields) {
    track(fields.source==='Featured'?'featured_open':'continue',fields);
    if (!modern) return;
    clearTimeout(exitTimer);
    if (!fields.tl) {pendingExit=null;return;}
    pendingExit={fields,hidden:false};
    exitTimer=setTimeout(()=>{
      if (!pendingExit || pendingExit.hidden) return;
      if (document.hidden) {leftPage();return;}
      track('nav_stay',fields);
      pendingExit=null;
    },4000);
  }
  function leftPage() {
    if (!pendingExit || pendingExit.hidden) return;
    clearTimeout(exitTimer);
    pendingExit.hidden=true;
    track('nav_hidden',pendingExit.fields);
  }
  function returned() {
    if (document.hidden || !pendingExit?.hidden) return;
    track('nav_return',pendingExit.fields);
    pendingExit=null;
  }
  if (modern) {
    window.addEventListener('pagehide',leftPage);
    window.addEventListener('pageshow',returned);
    document.addEventListener('visibilitychange',()=>document.hidden?leftPage():returned());
  }
  async function json(url, signal, headers={}) {
    const response = await fetch(url, {signal, credentials:'omit', headers:{Accept:'application/json',...headers}});
    if (!response.ok) throw Object.assign(new Error('HTTP ' + response.status), {status:response.status});
    return response.json();
  }
  function status(message) {
    feedback.textContent = message || '';
    feedback.hidden = !message;
  }
  function retry(action) {
    const button=node('button','retry',copy.retry);
    button.type='button';
    button.addEventListener('click',action,{once:true});
    feedback.replaceChildren(button);
    feedback.hidden=false;
  }
  function node(tag, className, text) {
    const e = document.createElement(tag);
    if (className) e.className = className;
    if (text != null) e.textContent = text;
    return e;
  }
  function lazyImage(img) {
    if (img.parentElement?.tagName==='PICTURE') {
      for (const source of img.parentElement.querySelectorAll('source[data-srcset]')) {
        source.srcset=source.dataset.srcset;
        delete source.dataset.srcset;
      }
    }
    img.src=img.dataset.src;
    delete img.dataset.src;
  }
  const posterObserver = 'IntersectionObserver' in window ? new IntersectionObserver(entries => {
    for (const e of entries) if (e.isIntersecting) {
      posterObserver.unobserve(e.target);
      lazyImage(e.target);
    }
  }, {rootMargin:modern?'0px':'100px 0px'}) : null;
  function observePosters(section) {
    for (const img of section.querySelectorAll('img[data-src]')) {
      if (posterObserver) posterObserver.observe(img);
      else { img.loading = 'lazy'; lazyImage(img); }
    }
  }
  const isCode = q => /^[a-z0-9]{4}$/i.test(q);
  function cleanQuery(text) {
    // Only unwrap a single caption code. Keep case-sensitive IDs and free text intact.
    const raw=text.trim();
    let s=raw.replace(/[！-～]/g, c=>String.fromCharCode(c.charCodeAt(0)-0xfee0))
      .replace(/^(?:🔎|🔍)\uFE0F?\s*/u,'').trim();
    const pairs={'【':'】','[':']','(':')','"':'"',"'":"'","“":"”","‘":"’","「":"」"};
    if (s && pairs[s[0]]===s[s.length-1]) s=s.slice(1,-1).trim();
    // Fully spaced single characters are distinct from a two-word title.
    if (/^[a-z0-9](?:\s+[a-z0-9]){3}$/i.test(s)) s=s.replace(/\s/g,'');
    return isCode(s)?s.toUpperCase():raw;
  }
  function nearbyCodes(code) {
    const candidates=new Set();
    for(let i=0;i<3;i++) {
      if (code[i]!==code[i+1]) candidates.add(code.slice(0,i)+code[i+1]+code[i]+code.slice(i+2));
    }
    return [...candidates];
  }

  function searchURL(q, mode, kind, n) {
    return api + 'search?' + new URLSearchParams({q, mode, kind, lang:page.lang, v:page.version, page:n});
  }
  function rankedCard(item, source, match) {
    const button = node('button','card');
    button.type = 'button';
    Object.assign(button.dataset,{cid:item.cid, series:item.series, rank:item.rank, source});
    const poster = node('span','poster');
    if (item.cover) {
      const img = node('img');
      img.width=320; img.height=427; img.alt=''; img.decoding='async'; img.dataset.src=item.cover;
      poster.append(img);
    }
    if (item.fallback) poster.append(node('span','language','English'));
    const info = node('span','info'), name = node('span','name',item.title), tags = node('span','tags');
    name.dir='auto'; info.append(name);
    for (const tag of item.tags) {const e=node('span','tag',tag);e.dir='auto';tags.append(e);}
    info.append(tags);
    if (match && (match.kind==='code' || match.kind==='id')) {
      button.dataset.query=match.value;
      button.dataset.expected=match.matched_id;
      info.append(node('small','',copy[match.kind]+' · '+match.value));
    }
    button.append(poster,info);
    return button;
  }
  // Build from the verified resolver output. Never merge browser attribution or click parameters.
  async function resolve(q, source, signal, expected, initial) {
    const yt = entry === '/yt' || entry === '/yt-code';
    const site = yt ? '2284' : '2250';
    const base = 'https://www.dramawavew2a.com/ads/101/'+site+'/view';
    const byCode = isCode(q);
    let item;
    const card = !yt && modern && initial && source === 'Search' &&
      config.pinned.find(c => q === c.code || q === c.content_id);
    if (card) {
      const type = byCode ? 'code' : 'content_id';
      const args = new URLSearchParams({af_c_id:card.routes[type].af_c_id,af_dp:card.content_id});
      item = {...card,query_type:type,route_mode:byCode?'code_exact':'published_clone',target_url:base+'?'+args};
    } else {
      const endpoint = '/api/public/'+(yt?'yt':'tt')+'-code/resolve?';
      const payload = await json(endpoint + new URLSearchParams({query:q,source}),signal,
        visit ? {[yt?'X-YT-Visit':'X-TT-Visit']:visit} : {});
      if (!payload || !payload.found || !payload.item) throw Error('No result');
      item = payload.item;
    }
    const cid = item.content_id;
    if (!/^[\w-]{10,32}$/.test(cid) || (expected && expected!==cid) ||
        !['Search','Featured'].includes(source) ||
        (byCode ? item.query_type!=='code' || item.code!==q.toUpperCase() || item.route_mode!=='code_exact'
                : item.query_type!=='content_id' || cid!==q ||
                  !(yt?['generic_fallback']:['generic_fallback','published_clone']).includes(item.route_mode))) {
      throw Error('Invalid selection');
    }
    const url = new URL(item.target_url), fields = url.searchParams;
    if (url.origin+url.pathname!==base || url.username || url.password || url.hash ||
        Array.from(fields).length!==2 || fields.get('af_dp')!==cid ||
        !/^[\w-]{1,128}$/.test(fields.get('af_c_id')||'')) throw Error('Invalid destination');
    let tl = '';
    if (visit && window.crypto?.subtle) {
      try {
        const key=[visit,source,item.route_mode,byCode?q.toUpperCase():'',cid].join('|');
        const hash=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(key));
        tl=Array.from(new Uint8Array(hash,0,12),x=>x.toString(16).padStart(2,'0')).join('');
        fields.set('af_adset',(yt?'-yl2-':'-tl2-')+tl);
      } catch (_) { tl=''; }
    }
    if (clip) {
      const cfg=config.ttClip;
      if (yt || cfg.source!==base || String(cfg.row.stid)!==site) throw Error('Invalid site');
      const target=TTClip.pack(cfg.row,fields);
      return {...item,tl,target_url:target.url,clipFields:fields,clipText:target.text};
    }
    if (page.arm!=='c') return {...item,tl,target_url:url.href};
    const cfg=config.settings;
    if (cfg.source!==base || String(cfg.row.stid)!==site) throw Error('Invalid site');
    const direct=makeOneLink(cfg.row,cfg.pixel,fields,'',Date.now());
    return {...item,tl,target_url:direct};
  }
  function closeSuggest() {suggest.hidden=true;suggest.replaceChildren();}
  function cancel() {
    serial++;
    clearTimeout(debounce);
    if (searchRequest) searchRequest.abort();
    if (pickRequest) pickRequest.abort();
    resetExact();
    $('results-title').textContent=copy.results;
    $('results-section').hidden=true; $('results-list').replaceChildren();
    $('results-more').disabled=false;
    found=null; resultsPage=0;
    closeSuggest(); status('');
    return serial;
  }
  function resetExact() {
    if (modern && selection) detail.back();
    watchFields=null;
    selection=null;
    $('guide').hidden=false;
    $('exact').hidden=true; $('watch').removeAttribute('href');
  }
  function lookupRequest() {
    const controller=new AbortController();
    const timer=setTimeout(()=>controller.abort('timeout'),8000);
    return {controller, stop:()=>clearTimeout(timer)};
  }
  async function openItem(q, source, expected, rank, displayResult=false, via='card', initial=false) {
    if (pickRequest) pickRequest.abort();
    const token=serial, task=lookupRequest();
    pickRequest=task.controller;
    const fields={source,q,via};
    if (rank && source==='Featured') Object.assign(fields,{rank, list:'dynamic',lang:page.lang});
    const copyTask=clip && !displayResult ? TTClip.begin() : null;
    track('attempt',fields);
    try {
      if (modern && source==='Search' && !isCode(q)) detail.warm(q);
      const item=await resolve(q,source,task.controller.signal,expected,initial);
      if (token!==serial || task.controller!==pickRequest) return false;
      const event={...fields,cid:item.content_id,mode:item.route_mode};
      if (item.tl) event.tl=item.tl;
      if (modern && source==='Featured') {
        startExit(event);
        location.assign(item.target_url);
      } else if (modern && item.query_type==='code') {
        selection=event;
        status('');
        detail.showCode(item,event);
        track('result',event);
      } else if (modern) {
        selection=event;
        status('');
        $('watch').href=item.target_url;
        detail.show(item,event);
        track('result',event);
        track('detail',event);
      } else if (displayResult) {
        selection=event;
        watchFields=item.clipFields;
        $('results-section').hidden=true;
        $('exact-title').textContent=item.title;
        $('exact-meta').textContent=isCode(q) ? copy.code+' · '+q.toUpperCase() :
          [(item.language||'').toUpperCase(),item.content_id].filter(Boolean).join(' · ');
        $('exact-description').textContent=item.description;
        const image=$('exact-cover');
        image.hidden=!item.cover_url;
        if (item.cover_url) image.src=item.cover_url; else image.removeAttribute('src');
        $('watch').href=item.target_url; $('exact').hidden=false; $('guide').open=false; $('guide').hidden=true;
        status('');
        if ($('watch').getBoundingClientRect().bottom>window.innerHeight) $('watch').scrollIntoView({block:'nearest'});
        track('result',event);
      } else {
        if (copyTask) {
          // Avoid unloading a pending write. A denied or stalled permission
          // must never keep the user on this page or start a second redirect.
          await Promise.race([copyTask.commit(item.clipText).catch(()=>false),
                              new Promise(done=>setTimeout(done,100))]);
          if (token!==serial || task.controller!==pickRequest) return false;
        }
        if (source==='Featured') track('featured_open',event);
        else {track('result',event);track('continue',event);}
        location.assign(item.target_url);
      }
      return true;
    } finally {copyTask?.cancel();task.stop();}
  }
  async function choose(q,source,expected,rank,button) {
    const token=++serial;
    if (!modern || !$('quickResult').hidden) resetExact();
    clearTimeout(debounce); closeSuggest(); status('');
    if (searchRequest) searchRequest.abort();
    searchRequest=new AbortController();
    $('results-more').disabled=false;
    if (button) {
      if (button.dataset.queryError) {button.lastElementChild.remove();delete button.dataset.queryError;}
      button.disabled=true; button.setAttribute('aria-busy','true');
    }
    try {await openItem(q,source,expected,rank,false,button?'card':'suggest');}
    catch(error) {
      if (serial!==token) return;
      const message=error.status===404?copy.empty:copy.retry;
      if(button){button.append(node('small','info',message));button.dataset.queryError='1';}
      else status(message);
      track('ui_error',{source,q,cid:expected,rank:rank||'',reason:String(error.status||'network')});
    } finally {if(button){button.disabled=false;button.removeAttribute('aria-busy');}}
  }
  function renderMatches(data,append) {
    if (modern) detail.results();
    if (!append) $('results-list').replaceChildren();
    for (const match of data.items) $('results-list').append(rankedCard(match.card,'Search',match));
    $('results-section').hidden=!$('results-list').childElementCount;
    $('results-more').hidden=!data.more;
    status($('results-section').hidden?copy.empty:'');
    observePosters($('results-list'));
  }
  // Look up suggestions only after a real 404. A candidate must be picked, then
  // verified against the live resolver before we show the Continue button.
  async function alternatives(q,token,signal) {
    const matches=await Promise.all(nearbyCodes(q).map(async code=>{
      try {
        const data=await json(searchURL(code,'suggest','',1),signal);
        return data.items.find(x=>x.kind==='code' && x.value===code && x.matched_id && x.card);
      } catch (_) {return null;}
    }));
    if (serial!==token || signal.aborted) return;
    for (const match of matches.filter(Boolean)) {
      const card=rankedCard(match.card,'Search',match);
      card.dataset.correction='1';
      $('results-list').append(card);
    }
    if ($('results-list').childElementCount) {
      $('results-title').textContent=copy.similar;
      $('results-section').hidden=false;
      observePosters($('results-list'));
    }
  }
  async function submit(text,kind='',expected='',initial=false) {
    const q=kind?text.trim():cleanQuery(text);
    const token=cancel();
    if (!q) return;
    const code=!kind && isCode(q);
    const exact=code || (!kind && /^[a-zA-Z0-9_-]{10,32}$/.test(q));
    if (code) input.value=q;
    input.blur();
    $('guide').open=false;
    if (!initial) track('query_submit',{source:'Search'});
    searchRequest=new AbortController();
    const {signal}=searchRequest;
    const cleaned=code && text.trim().toUpperCase()!==q;
    const via=expected?'correction':cleaned?'cleaned':'submit';
    if (exact) {
      try {
        if (await openItem(q,'Search',expected,0,true,via,initial)) return;
      } catch (error) {
        if (token!==serial) return;
        if (error.status!==404) {
          track('ui_error',{source:'Search',q,via,reason:String(error.status||'network')});
          if (code || expected) {retry(()=>submit(q,kind,expected));return;}
        }
        if (expected) {status(copy.check);return;}
      }
    }
    try {
      const data=await json(searchURL(q,'results',kind,1),signal);
      if (serial!==token) return;
      found={q,kind};resultsPage=1;
      renderMatches(data,false);
      if (!data.items.length) {
        track('search_empty',{source:'Search',via,format:code?'code':'other'});
        if (code) {
          status(copy.check);
          await alternatives(q,token,signal);
        }
      }
    } catch (_) {if (serial===token) retry(()=>submit(q,kind,expected));}
  }
  function schedule() {
    const token=cancel(), q=cleanQuery(input.value);
    if (modern) detail.results();
    if (!q || composing) return;
    debounce=setTimeout(async()=>{
      searchRequest=new AbortController();
      try {
        const data=await json(searchURL(q,'suggest','',1),searchRequest.signal);
        if (token!==serial || document.activeElement!==input) return;
        for (const match of data.items) {
          const b=node('button'); b.type='button';
          const value=match.kind==='title' && match.value!==match.card.title
            ? match.card.title+' · '+match.value : match.value;
          b.append(node('span','kind',copy[match.kind]),node('span','text',match.kind==='code'?value+' · '+match.card.title:value));
          b.addEventListener('click',()=>{
            if (match.kind==='tag') {input.value=match.value;submit(match.value,'tag');}
            else {
              const identity=match.kind==='code'||match.kind==='id';
              track('query_submit',{source:'Search'});
              choose(identity?match.value:match.card.cid,'Search',identity?match.matched_id:match.card.cid,0);
            }
          });
          suggest.append(b);
        }
        suggest.hidden=!suggest.childElementCount;
      } catch (_) {if (token===serial) closeSuggest();}
    },200);
  }
  $('form').addEventListener('submit',e=>{e.preventDefault();if(!composing) submit(input.value);});
  input.addEventListener('input',schedule);
  input.addEventListener('compositionstart',()=>{composing=true;cancel();});
  input.addEventListener('compositionend',()=>{composing=false;schedule();});
  document.addEventListener('pointerdown',e=>{if(!suggest.contains(e.target)&&e.target!==input)closeSuggest();});
  document.addEventListener('keydown',e=>{
    if(e.key==='Escape') closeSuggest();
    if(e.key==='ArrowDown' && !suggest.hidden && (e.target===input||suggest.contains(e.target))){
      e.preventDefault();(e.target===input?suggest.firstElementChild:e.target.nextElementSibling)?.focus();
    }
    if(e.key==='ArrowUp' && suggest.contains(e.target)){e.preventDefault();(e.target.previousElementSibling||input).focus();}
  });
  $('results-more').addEventListener('click',async()=>{
    if (!found || $('results-more').disabled) return;
    const token=serial, n=resultsPage+1;
    $('results-more').disabled=true;
    try {
      const data=await json(searchURL(found.q,'results',found.kind,n),searchRequest.signal);
      if(token===serial){renderMatches(data,true);resultsPage=n;}
    } catch(_){if(token===serial)status(copy.retry);}
    finally {if(token===serial)$('results-more').disabled=false;}
  });
  document.addEventListener('click',e=>{
    const b=e.target.closest('button.card');
    if (b && b.dataset.correction) {
      input.value=b.dataset.query;
      submit(input.value,'',b.dataset.expected);
      return;
    }
    if (b) choose(b.dataset.query||b.dataset.cid,b.dataset.source,b.dataset.expected||b.dataset.cid,b.dataset.rank,b);
  });
  let watchFields=null, lastWatch=0;
  function outbound(e) {
    if (clip) {
      if (!selection || !watchFields || Date.now()-lastWatch<800) {e.preventDefault();return;}
      try {
        const target=TTClip.pack(config.ttClip.row,watchFields);
        e.currentTarget.href=target.url;
        lastWatch=Date.now();
        TTClip.write(target.text).catch(()=>{});
      } catch (_) { e.preventDefault();status(copy.retry);return; }
    }
    if (selection) startExit(selection);
  }
  $('watch').addEventListener('click',outbound);
  if (!modern) $('guide').addEventListener('toggle',()=>{
    if ($('guide').open) {
      track('guide');
    }
  });
  // Changing the interface language keeps this same page assignment and search index.
  async function changeLanguage(lang) {
    if (lang===page.initialLocale || loadingFeed) return false;
    loadingFeed=true;
    try {
      const data=await json(api+'feed/'+page.version+'/'+lang+'/1.json');
      if (data.version!==page.version || data.page!==1 || !data.messages?.action) throw new Error('Invalid locale page');
      cancel();
      page.lang=page.initialLocale=lang;
      Object.assign(copy,data.messages);
      feed.replaceChildren();
      seen.clear();
      for (const item of data.items) {
        seen.add(item.series);
        feed.append(rankedCard(item,'Featured'));
      }
      feedPage=1; hasMore=data.more; feedFailed=false;
      $('next').hidden=!hasMore; $('ending').hidden=hasMore;
      return true;
    } finally {loadingFeed=false;}
  }
  async function nextFeed() {
    if (!hasMore || loadingFeed) return;
    loadingFeed=true;
    const button=$('next'); button.disabled=true;
    try {
      const n=feedPage+1;
      const data=await json(api+'feed/'+page.version+'/'+page.lang+'/'+n+'.json');
      if (data.version!==page.version || data.page!==n) throw new Error('Invalid feed page');
      for(const item of data.items) {
        if(seen.has(item.series))continue;
        seen.add(item.series); feed.append(rankedCard(item,'Featured'));
      }
      feedPage=n; hasMore=data.more; feedFailed=false;
      button.textContent=copy.more; button.hidden=!hasMore; $('ending').hidden=hasMore;
      observePosters(feed);
    } catch(_) {feedFailed=true;button.textContent=copy.retry;}
    finally {loadingFeed=false;button.disabled=false;}
  }
  if (modern) detail=createTTDetails({$,page,copy,config,track,node,observePosters,rankedCard,changeLanguage,
    outbound,closeSuggest,cancel,schedule,submit,status,input,feed});
  $('next').addEventListener('click',nextFeed);
  if (hasMore && 'IntersectionObserver' in window) new IntersectionObserver(entries=>{
    if (entries.some(e=>e.isIntersecting) && !feedFailed) nextFeed();
  },{rootMargin:'160px 0px'}).observe($('next'));
  observePosters(feed);
  track('page_ready');
  if (modern) {
    const q=presetTT(params);
    if(q) {input.value=q;submit(q,'','',true);}
  }
  track('featured_list',{source:'Featured',list:'dynamic',lang:page.lang,fallback:String(!!feed.querySelector('.language'))});
})();
