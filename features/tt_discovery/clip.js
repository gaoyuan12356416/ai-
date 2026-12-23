// Loaded only on TT's original-layout OneLink arm. Values come from the
// validated public route and must never be supplemented by the entry query.
const TTClip = (() => {
  'use strict';
  function pack(row, fields) {
    const now=Date.now();
    const url=makeOneLink(row,null,fields,'',now);
    const p=new URL(url).searchParams;
    const route=new URL(p.get('af_dp'));
    const detail=new URL(route.searchParams.get('redirect'),'https://dramawave.app');
    const id=detail.searchParams.get('id');
    if (route.protocol!=='dramawave:' || route.hostname!=='dramawave.app' ||
        detail.pathname!=='/detail' || id!==fields.get('af_dp') ||
        p.get('af_dp')!==p.get('deep_link_value') ||
        p.get('af_c_id')!==fields.get('af_c_id') ||
        detail.searchParams.get('campaign_id')!==p.get('af_c_id') ||
        fields.get('af_adset')!==p.get('af_adset')) throw Error('Invalid TT app route');
    // 2049 AppsFlyer clipboard protocol, including the anonymous visit marker.
    const keys=['pid','af_sub1','af_sub2','af_sub3','af_sub4','af_sub5','c','af_c_id','af_ad','af_ad_id',
                'af_adset','af_adset_id','af_channel','af_siteid','af_sub_siteid'];
    const escaped=new Set(['af_sub4','c','af_ad','af_adset']);
    const tags=keys.filter(k=>p.get(k)).map(k=>k+'='+(escaped.has(k)?encodeURIComponent(p.get(k)):p.get(k)));
    const text='1 https://mydramawave.com?redirect='+encodeURIComponent('/detail?id=')+id+' '+
      tags.join('&')+'&dm_timestamp='+now+'&event_time='+now;
    return {url,text};
  }

  function legacy(text) {
    const box=document.createElement('textarea'), prev=document.activeElement;
    try {
      const selection=window.getSelection();
      const range=selection?.rangeCount?selection.getRangeAt(0).cloneRange():null;
      box.value=text; box.readOnly=true;
      box.style.cssText='position:fixed;left:-9999px;top:0;opacity:.01;font-size:16px';
      document.body.append(box); box.focus({preventScroll:true});
      box.select(); box.setSelectionRange(0,text.length);
      const ok=document.execCommand('copy');
      if(range) {selection.removeAllRanges();selection.addRange(range);}
      return ok;
    } catch (_) {return false;}
    finally {
      box.remove();
      try {prev?.focus({preventScroll:true});} catch (_) {}
    }
  }
  async function write(text) {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (_) {}
    return legacy(text);
  }

  // Cards and suggestions require the live resolver. On WebKit reserve the
  // gesture with a promise of text. Reject it on a miss, cancellation or stale
  // response. No previous clipboard contents are read, even on failure.
  function begin() {
    let accept, reject, pending;
    try {
      if (typeof ClipboardItem==='function' && navigator.clipboard?.write) {
        const blob=new Promise((yes,no)=>{accept=yes;reject=no;});
        blob.catch(()=>{});
        const item=new ClipboardItem({'text/plain':blob});
        pending=navigator.clipboard.write([item]).then(()=>true,()=>false);
      }
    } catch (_) {}
    let done=false;
    return {
      cancel() { if(!done) {done=true;reject?.(new Error('No selection'));} },
      async commit(text) {
        if(done)return;
        done=true;
        if (!pending) return write(text);
        try {
          accept(new Blob([text],{type:'text/plain'}));
          if (await pending) return true;
        } catch (_) {}
        return write(text);
      }
    };
  }
  return {pack,begin,write};
})();
