'use strict';
// B uses the same ranked catalog and validated live destinations as A.
function createTTDetails({$,page,copy,config,track,node,observePosters,rankedCard,changeLanguage,
                          outbound,closeSuggest,cancel,schedule,submit,status,input,feed}) {
  const sheet=$('sheet'), video=$('video'), saves=new Map();
  const languageNames=['English','简体中文','繁體中文','العربية','Čeština','Deutsch','Ελληνικά','Español',
    'Français','हिन्दी','Bahasa Indonesia','Italiano','日本語','한국어','Bahasa Melayu','Polski',
    'Português','Română','Русский','ไทย','Filipino','Türkçe','Tiếng Việt'];
  const localeNames=new Map('en zh-hans zh-tw ar cs de el es fr hi id it ja ko ms pl pt ro ru th tl tr vi'
    .split(' ').map((k,i)=>[k,languageNames[i]]));
  let current=null, scroll=0, previous=null, all=false, columns, opened=false;

  function localize() {
    const locale=page.initialLocale;
    document.documentElement.lang=locale==='zh-tw'?'zh-Hant':locale;
    document.documentElement.dir=locale==='ar'?'rtl':'ltr';
    $('langName').textContent=locale.split('-')[0].toUpperCase();
    input.placeholder=copy.hint;
    for(const el of document.querySelectorAll('[data-i]')) el.textContent=copy[el.dataset.i];
    for(const el of document.querySelectorAll('[data-label]')) el.setAttribute('aria-label',copy[el.dataset.label]);
    results();
    const tags=new Map();
    for(const t of feed.querySelectorAll('.tag')) tags.set(t.textContent,(tags.get(t.textContent)||0)+1);
    const categories=$('categories'), first=node('button','',copy.all);
    categories.replaceChildren(first);
    first.setAttribute('aria-pressed','true');
    first.onclick=reset;
    for (const [tag] of [...tags].sort((a,b)=>b[1]-a[1]).slice(0,10)) {
      const b=node('button','',tag);
      b.onclick=()=>{
        input.value=tag;
        submit(tag,'tag');
        $('form').scrollIntoView({block:'center'});
      };
      categories.append(b);
    }
    all=false;
    arrange(true);
    observePosters(feed);
  }
  function clone(el) {
    const c=el.cloneNode(true);
    c.hidden=false;c.disabled=false;c.removeAttribute('aria-busy');
    if(c.dataset.queryError){c.lastElementChild.remove();delete c.dataset.queryError;}
    return c;
  }
  function arrange(force=false) {
    const n=parseInt(getComputedStyle(feed).getPropertyValue('--cols'),10)||3;
    if(!force && n===columns) return;
    columns=n;
    const picks=$('picks');
    picks.replaceChildren();
    $('highlights').hidden=all || !feed.children.length;
    Array.from(feed.children).forEach((card,i)=>{
      card.hidden=!all && i<n;
      if(card.hidden) picks.append(clone(card));
    });
    feed.removeAttribute('data-seeded');
    observePosters(picks);
  }
  window.addEventListener('resize',()=>arrange());
  $('all').onclick=()=>{
    all=true; arrange(true);
    $('browse').scrollIntoView({block:'start'});
  };
  function reset() {
    input.value='';
    cancel(); results();
    if(all){all=false;arrange(true);}
    window.scrollTo(0,0);
  }
  function results() {
    $('results-title').textContent=copy.results;
    $('empty').hidden=!input.value;
  }
  $('reset').onclick=$('homeLogo').onclick=reset;
  $('empty').onclick=()=>{reset();input.focus();};
  input.addEventListener('input',()=>{$('empty').hidden=!input.value;});
  function showSheet(id,title) {
    closeSuggest();
    $('sheetTitle').textContent=title;
    for(const part of ['options','movie','howto']) $(part).hidden=part!==id;
    if (sheet.showModal) sheet.showModal(); else sheet.setAttribute('open','');
    sheet.scrollTop=0;
  }
  function clearVideo(){
    if(video.hasAttribute('src')){video.pause();video.removeAttribute('src');video.load();}
  }
  function close() {
    if(sheet.close) sheet.close(); else {sheet.removeAttribute('open');clearVideo();}
  }
  $('close').onclick=close;
  sheet.onclose=clearVideo;
  sheet.addEventListener('click',e=>{
    const r=sheet.getBoundingClientRect();
    if(e.target===sheet && (e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom))close();
  });
  $('guide').onclick=()=>{
    track('guide');
    const img=document.querySelector('.captionSample>img');
    if (!img.src) img.src=img.dataset.src;
    showSheet('howto',copy.guide);
  };
  $('try').onclick=()=>{
    close();input.value='A09G';input.focus();schedule();
  };
  $('lang').onclick=()=>{
    const options=$('options'); options.replaceChildren();
    for(const [lang,name] of localeNames){
      const button=node('button','',name+(lang===page.initialLocale?'  ✓':''));
      button.lang=lang;
      button.onclick=async()=>{
        close();
        if (lang===page.initialLocale) return;
        try {
          if (await changeLanguage(lang)) {input.value='';localize();window.scrollTo(0,0);}
          else status(copy.retry);
        } catch (_) {status(copy.retry);}
      };
      options.append(button);
    }
    showSheet('options',copy.language);
  };
  $('saves').onclick=()=>{
    reset();
    $('results-title').textContent=copy.saved;
    $('results-more').hidden=true;
    for (const {item,event,tags} of [...saves.values()].reverse()) {
      const b=rankedCard({cid:item.content_id,series:item.content_id,rank:event.rank||'',
        cover:item.cover_url,title:item.title,tags},event.source);
      // Re-resolve on re-open, including expected CID for recycled short codes.
      b.dataset.query=event.q;b.dataset.expected=item.content_id;
      $('results-list').append(b);
    }
    if(!saves.size)$('results-list').append(node('p','no-saves',copy.noSaves));
    $('results-section').hidden=false; observePosters($('results-list'));
  };
  function bookmark() {
    const has=saves.has(current.item.content_id);
    const label=has?copy.added:copy.save;
    $('save').setAttribute('aria-pressed',String(has));
    $('save').setAttribute('aria-label',label);
    $('save').querySelector('span').textContent=label;
    $('saves').classList.toggle('marked',saves.size>0);
  }
  $('save').onclick=()=>{
    const id=current.item.content_id;
    if(saves.has(id)) saves.delete(id);
    else {saves.set(id,current);track('save',current.event);}
    bookmark();
  };
  $('movieLink').addEventListener('click',outbound);
  $('preview').onclick=()=>{
    const {item,event}=current;
    $('movieTitle').textContent=item.title;
    $('movieLink').href=item.target_url;
    showSheet('movie',copy.preview);
    video.onplaying=()=>{video.onplaying=null;track('preview',event);};
    video.src=config.clips[item.content_id];
    video.play().catch(()=>{});
  };
  function show(item,event) {
    if(!opened) {
      previous=document.activeElement;
      scroll=window.scrollY;
      try {history.pushState({ttDetail:true},'',location.href);} catch (_) {}
    }
    opened=true;input.blur();
    const isCode=/^[a-z0-9]{4}$/i.test(event.q);
    const cards=Array.from(feed.children);
    const origin=cards.find(c=>c.dataset.cid===item.content_id) ||
      Array.from($('results-list').children).find(c=>c.dataset.cid===item.content_id);
    const tags=origin?Array.from(origin.querySelectorAll('.tag'),t=>t.textContent):[];
    current={item,event,tags};
    $('exact-title').textContent=item.title;
    $('exact-description').textContent=item.description;
    $('codeTag').hidden=!isCode;
    $('exact-meta').textContent=copy.code+' · '+event.q.toUpperCase();
    $('genreLine').replaceChildren(...(tags.length?tags:[(item.language||'').toUpperCase()]).map(t=>node('span','',t)));
    const cover=$('exact-cover'), fallback=origin?.querySelector('img');
    cover.hidden=!item.cover_url;
    cover.onerror=()=>{
      cover.onerror=null;
      if(fallback)cover.src=fallback.dataset.src||fallback.src;
      else cover.hidden=true;
    };
    if(item.cover_url)cover.src=item.cover_url;else cover.removeAttribute('src');
    $('preview').hidden=!config.clips[item.content_id];
    $('actions').classList.toggle('with-preview',!$('preview').hidden);
    bookmark();
    const others=$('others');
    others.replaceChildren(...cards.filter(c=>c.dataset.cid!==item.content_id).slice(0,6).map(clone));
    $('related').hidden=!others.children.length;
    $('home').hidden=true;$('exact').hidden=false;
    observePosters(others);
    window.scrollTo(0,0);
    $('exact-title').focus({preventScroll:true});
  }
  function back() {
    if(!opened)return;
    opened=false;
    if(sheet.open)close();
    $('home').hidden=false;$('exact').hidden=true;
    $('watch').removeAttribute('href');
    $('movieLink').removeAttribute('href');
    window.scrollTo(0,scroll);
    previous?.focus({preventScroll:true});
  }
  function leave(search) {
    if(history.state?.ttDetail) history.back();
    back();
    if(search){window.scrollTo(0,0);input.focus();}
  }
  $('back').onclick=()=>leave(false);
  $('goSearch').onclick=()=>leave(true);
  window.addEventListener('popstate',()=>{if(opened)back();});
  localize();
  return {show,back,results};
}
