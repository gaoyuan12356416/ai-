// Included in the existing B page, never in production /tt. Only a validated
// live response can supply destination + attribution, including on repeat visits.
export function fastEntry($, page, entry, copy) {
  const seed=$('pilotSeed');
  const card=seed?JSON.parse(seed.textContent):null;
  const cached=!!page.lookup;
  if(cached && !entry.has('code') && !entry.has('af_dp'))entry.set('code',card.code);
  let first=true;
  function take(q,source) {
    if(!first)return null;
    first=false;
    return card && source==='Search' && q===card.code ? card : null;
  }
  async function lookup(q,source,signal,initial) {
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
      const viewer=response.headers.get('X-TT-Viewer');
      if(!/^[0-9a-f:.]{3,45}$/i.test(viewer))throw Error('Missing request context');
      page.viewer=viewer;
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
  return {cached,card,take,lookup,link};
}
