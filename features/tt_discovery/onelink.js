// Keep only the configured OneLink routing keys, public ID and optional anonymous visit marker.
function makeOneLink(row,pixel,query,_cookies,now) {
  const dest = new URL(row.l), id=query.get('af_dp'), campaign=query.get('af_c_id');
  if (dest.origin!=='https://dramawave.onelink.me' || dest.username || dest.password || dest.hash ||
      !/^\/[\w-]+(?:\/[\w-]*)?$/.test(dest.pathname) || !row.pid || Number(row.tp)===1 ||
      !/^[\w-]{10,32}$/.test(id||'') || !/^[\w-]{1,128}$/.test(campaign||'')) throw Error('Invalid OneLink');
  const p=dest.searchParams;
  for (const key of [...p.keys()]) {
    if (!['is_retargeting','af_reengagement_window','af_inactivity_window','af_click_lookback'].includes(key)) p.delete(key);
  }
  const detail=new URLSearchParams({id,dpsource:'W2A',timestamp:String(now),campaign_id:campaign,
    af_site_id:row.stid,af_sub_site_id:row.gld,af_sub5:row.sub5});
  const scheme=new URL('dramawave://dramawave.app');
  scheme.searchParams.set('redirect','/detail?'+detail);
  const fields={pid:row.pid,af_c_id:campaign,af_siteid:row.stid,af_sub_siteid:row.gld,
    af_sub5:row.sub5,af_click_lookback:row.lb,af_force_deeplink:'true',
    af_dp:scheme.href,deep_link_value:scheme.href};
  for (const [k,v] of Object.entries(fields)) if(v!=null && v!=='') p.set(k,String(v));
  const marker=query.get('af_adset');
  if (/^-(?:tl2|yl2)-[0-9a-f]{24}$/.test(marker||'')) p.set('af_adset',marker);
  dest.search=p.toString().replace(/\+/g,'%20');
  const inner=new URL(dest.searchParams.get('af_dp'));
  if (inner.href!==dest.searchParams.get('deep_link_value') ||
      new URL(inner.searchParams.get('redirect'),'https://dramawave.app').searchParams.get('id')!==id) {
    throw Error('Invalid deep link');
  }
  return dest.href;
}

// Called only after resolving a server-owned public destination.
function presetTT(entry) {
  if (!entry.has('af_dp') && !entry.has('code')) return '';
  if (entry.getAll('af_dp').length+entry.getAll('code').length!==1) return null;
  const code=entry.get('code');
  if (code!==null) return /^[a-z0-9]{4}$/i.test(code)?code.toUpperCase():null;
  const id=entry.get('af_dp');
  return /^[\w-]{10,32}$/.test(id)?id:null;
}

// End of the code shared with the YouTube bundle.
function pinnedRoute() { throw Error('Use the verified public card'); }
