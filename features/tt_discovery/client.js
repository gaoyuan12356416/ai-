(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const page = document.documentElement.dataset;
  const copy = JSON.parse($('copy').textContent);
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
    const account = new URLSearchParams(location.search).get('af_adset_id') || '';
    if (/^@?[A-Za-z0-9_.-]{1,48}$/.test(account)) p.set('account', account);
    const url = '/api/public/tt-landing/event?' + p;
    try {
      if (!navigator.sendBeacon || !navigator.sendBeacon(url))
        fetch(url, {method:'POST', keepalive:true, credentials:'omit'}).catch(() => {});
    } catch (_) {}
  }
  async function json(url, signal) {
    const response = await fetch(url, {signal, credentials:'omit', headers:{Accept:'application/json'}});
    if (!response.ok) throw Object.assign(new Error('HTTP ' + response.status), {status:response.status});
    return response.json();
  }
  function status(message) {
    feedback.textContent = message || '';
    feedback.hidden = !message;
  }
  function node(tag, className, text) {
    const e = document.createElement(tag);
    if (className) e.className = className;
    if (text != null) e.textContent = text;
    return e;
  }
  function lazyImage(img) {
    img.src = img.dataset.src;
    delete img.dataset.src;
  }
  const posterObserver = 'IntersectionObserver' in window ? new IntersectionObserver(entries => {
    for (const e of entries) if (e.isIntersecting) {
      posterObserver.unobserve(e.target);
      lazyImage(e.target);
    }
  }, {rootMargin:'100px 0px'}) : null;
  function observePosters(section) {
    for (const img of section.querySelectorAll('img[data-src]')) {
      if (posterObserver) posterObserver.observe(img);
      else { img.loading = 'lazy'; lazyImage(img); }
    }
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
  function bridge() {
    // Load the existing resolver/attribution checks only for a real selection.
    if (!bridgePromise) bridgePromise=import(page.bridge)
      .then(() => window.TTDramaCodeBridge)
      .catch(error => {bridgePromise=null;throw error;});
    return bridgePromise;
  }
  async function resolve(q, source, signal, expected) {
    const url='/api/public/tt-code/resolve?'+new URLSearchParams({query:q,source});
    const [rules,payload]=await Promise.all([bridge(),json(url,signal)]);
    const item=rules.normalizeCodeResolvePayload(payload,q,source);
    if (expected && item.content_id!==expected) throw new Error('The selected short code changed');
    return item;
  }
  function closeSuggest() {suggest.hidden=true;suggest.replaceChildren();}
  function cancel() {
    serial++;
    clearTimeout(debounce);
    if (searchRequest) searchRequest.abort();
    if (pickRequest) pickRequest.abort();
    selection=null;
    $('exact').hidden=true; $('watch').removeAttribute('href');
    $('results-section').hidden=true; $('results-list').replaceChildren();
    $('results-more').disabled=false;
    found=null; resultsPage=0;
    closeSuggest(); status('');
    return serial;
  }
  function lookupRequest() {
    const controller=new AbortController();
    const timer=setTimeout(()=>controller.abort('timeout'),8000);
    return {controller, stop:()=>clearTimeout(timer)};
  }
  async function openItem(q, source, expected, rank, displayResult=false) {
    if (pickRequest) pickRequest.abort();
    const token=serial, task=lookupRequest();
    pickRequest=task.controller;
    const fields={source,q};
    if (rank && source==='Featured') Object.assign(fields,{rank, list:'dynamic',lang:page.lang});
    track('attempt',fields);
    try {
      const item=await resolve(q,source,task.controller.signal,expected);
      if (token!==serial || task.controller!==pickRequest) return false;
      const event={...fields,cid:item.content_id,mode:item.route_mode};
      if (displayResult) {
        selection=event;
        $('results-section').hidden=true;
        $('exact-title').textContent=item.title;
        $('exact-meta').textContent=(item.language || '').toUpperCase()+' · '+item.content_id;
        $('exact-description').textContent=item.description;
        const image=$('exact-cover');
        image.hidden=!item.cover_url;
        if (item.cover_url) image.src=item.cover_url; else image.removeAttribute('src');
        $('watch').href=item.target_url; $('exact').hidden=false; $('guide').open=false;
        track('result',event);
      } else {
        if (source==='Featured') track('featured_open',event);
        else {track('result',event);track('continue',event);}
        location.assign(item.target_url);
      }
      return true;
    } finally {task.stop();}
  }
  async function choose(q,source,expected,rank,button) {
    const token=++serial;
    clearTimeout(debounce); closeSuggest(); status('');
    if (searchRequest) searchRequest.abort();
    searchRequest=new AbortController();
    $('results-more').disabled=false;
    if (button) {
      if (button.dataset.queryError) {button.lastElementChild.remove();delete button.dataset.queryError;}
      button.disabled=true; button.setAttribute('aria-busy','true');
    }
    try {await openItem(q,source,expected,rank);}
    catch(error) {
      if (serial!==token) return;
      const message=error.status===404?copy.empty:copy.retry;
      if(button){button.append(node('small','info',message));button.dataset.queryError='1';}
      else status(message);
      track('ui_error',{source,q,cid:expected,rank:rank||'',reason:String(error.status||'network')});
    } finally {if(button){button.disabled=false;button.removeAttribute('aria-busy');}}
  }
  function renderMatches(data,append) {
    if (!append) $('results-list').replaceChildren();
    for (const match of data.items) $('results-list').append(rankedCard(match.card,'Search',match));
    $('results-section').hidden=!$('results-list').childElementCount;
    $('results-more').hidden=!data.more;
    status($('results-section').hidden?copy.empty:'');
    observePosters($('results-list'));
  }
  async function submit(q,kind='') {
    q=q.trim();
    const token=cancel();
    if (!q) return;
    const exact=!kind && (/^[a-z0-9]{4}$/i.test(q) || /^[a-zA-Z0-9_-]{10,32}$/.test(q));
    searchRequest=new AbortController();
    const fuzzy=json(searchURL(q,'results',kind,1),searchRequest.signal)
      .then(data=>({data}),error=>({error}));
    if (exact) {
      try {
        if (await openItem(q,'Search','',0,true)) return;
      } catch (error) {
        if (token!==serial) return;
        if (error.status!==404) track('ui_error',{source:'Search',q,reason:String(error.status||'network')});
      }
    }
    const {data,error}=await fuzzy;
    if (serial!==token) return;
    if (error) {status(copy.retry);return;}
    found={q,kind}; resultsPage=1;
    renderMatches(data,false);
  }
  function schedule() {
    const token=cancel(), q=input.value.trim();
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
          b.append(node('span','kind',copy[match.kind]),node('span','text',value));
          b.addEventListener('click',()=>{
            if (match.kind==='tag') {input.value=match.value;submit(match.value,'tag');}
            else {
              const identity=match.kind==='code'||match.kind==='id';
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
    if (b) choose(b.dataset.query||b.dataset.cid,b.dataset.source,b.dataset.expected||b.dataset.cid,b.dataset.rank,b);
  });
  $('watch').addEventListener('click',()=>{if(selection)track('continue',selection);});
  $('guide').addEventListener('toggle',()=>{
    if ($('guide').open) {
      const img=$('guide').querySelector('[data-guide-src]');
      if (img){img.src=img.dataset.guideSrc;delete img.dataset.guideSrc;}
      track('guide');
    }
  });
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
  $('next').addEventListener('click',nextFeed);
  if (hasMore && 'IntersectionObserver' in window) new IntersectionObserver(entries=>{
    if (entries.some(e=>e.isIntersecting) && !feedFailed) nextFeed();
  },{rootMargin:'160px 0px'}).observe($('next'));
  observePosters(feed);
  track('page_ready');
  track('featured_list',{source:'Featured',list:'dynamic',lang:page.lang,fallback:String(!!feed.querySelector('.language'))});
})();
