// Included in the isolated B preview. An exact versioned pilot can carry its
// validated public attribution fields. Other selections use the live resolver.
export function fastEntry($, page, entry, copy, origin, pinned) {
  const seed=$('pilotSeed');
  const card=seed?JSON.parse(seed.textContent):null;
  const cached=!!page.lookup;
  if(cached && !entry.has('code') && !entry.has('af_dp'))entry.set('code',card.code);
  let first=true,viewer=page.viewer;
  function take(q,source) {
    if(!first)return null;
    first=false;
    return card && source==='Search' && (q===card.code || (card.routes && q===card.content_id))?card:null;
  }
  async function lookup(q,source,signal,initial) {
    if(cached && initial?.routes){
      const boot=pinned(initial,q,source,origin,performance);
      viewer=boot.viewer;
      return boot.payload;
    }
    const live=$('pilotLive');
    if(!cached && initial && live) {
      let data;
      try {data=JSON.parse(live.textContent);} catch {}
      live.remove();
      if(data?.found===true && data.item?.code===q)return data;
    }
    const path=page.lookup||'/api/public/tt-code/resolve';
    const response=await fetch(path+'?'+new URLSearchParams({query:q,source}),{
      signal,credentials:'omit',cache:'no-store',priority:'high',headers:{Accept:'application/json'}
    });
    if(!response.ok)throw Object.assign(Error('Lookup failed'),{status:response.status});
    if(cached){
      const address=response.headers.get('X-TT-Viewer');
      if(!/^[0-9a-f:.]{3,45}$/i.test(address))throw Error('Missing request context');
      viewer=address;
    }
    return response.json();
  }
  function link(item) {
    for(const id of ['watch','movieLink']){
      const a=$(id);
      const pending=item && !item.target_url;
      if(item?.target_url)a.href=item.target_url;
      else a.removeAttribute('href');
      if(pending){
        a.setAttribute('aria-busy','true');
        a.setAttribute('aria-disabled','true');
      } else {
        a.removeAttribute('aria-busy');
        a.removeAttribute('aria-disabled');
      }
      a.querySelector('span').textContent=pending?
        (/^zh/i.test(document.documentElement.lang)?'正在获取观看链接…':'Loading link…'):copy.out;
    }
  }
  return {cached,card,take,lookup,link,get viewer(){return viewer;}};
}
