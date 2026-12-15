// Keep the fixed public fields only. Do not store a complete target, device,
// timestamp, visitor, cookie, incoming click ID or a user-supplied URL.
export function publicRoute(item,card,kind) {
  const code=kind==='code';
  if((!code && kind!=='content_id') || item.query_type!==kind ||
      item.content_id!==card.content_id ||
      item.route_mode!==(code?'code_exact':'published_clone'))throw Error('Wrong pinned identity');
  const target=new URL(item.target_url);
  const keys=['c','af_c_id','af_adset','af_adset_id','af_ad','af_ad_id','af_channel'];
  const q=target.searchParams;
  if(q.get('af_dp')!==card.content_id || !q.get('c') || !q.get('af_c_id') ||
     q.get('af_channel')!==(code?'TT':'Search') ||
     [...q.keys()].length!==keys.length+1 ||
     !keys.every(k=>q.getAll(k).length===1 && q.get(k).length<=512 && !/[\x00-\x1f]/.test(q.get(k))))
    throw Error('Unexpected fixed campaign fields');
  return Object.fromEntries(keys.map(k=>[k,q.get(k)]));
}

// This function also runs inside the pinned page. The trusted site origin
// comes from the approved builder settings. Neither URL parameters nor the
// card can provide a different host, scheme, device or visitor identity.
export function pinnedRoute(card,q,source,origin,perf){
  const {content_id,code,title,language,cover_url,description}=card;
  const byCode=q===code;
  if(source!=='Search' || (!byCode && q!==content_id) || !/^[A-Z0-9]{4}$/.test(code) ||
    !/^[\w-]{10,32}$/.test(content_id))throw Error('Invalid pilot selection');
  const query_type=byCode?'code':'content_id';
  const fields=card.routes[query_type];
  if(!fields?.c || !fields.af_c_id || fields.af_channel!==(byCode?'TT':'Search'))
    throw Error('Missing pilot attribution');
  const target=new URL(origin);
  target.searchParams.set('af_dp',content_id);
  for(const k of ['c','af_c_id','af_adset','af_adset_id','af_ad','af_ad_id','af_channel']){
    if(typeof fields[k]!=='string')throw Error('Invalid campaign field');
    target.searchParams.set(k,fields[k]);
  }
  let viewer;
  try{
    const entries=perf.getEntriesByType('navigation')[0].serverTiming.filter(e=>e.name==='ttviewer');
    if(entries.length===1){
      const value=entries[0].description;
      if(typeof value==='string' && /^[a-f0-9.:]{3,45}$/i.test(value)){
        const v6=value.includes(':');
        if(v6 || /^(?:\d{1,3}\.){3}\d{1,3}$/.test(value)){
          const ip=new URL('https://'+(v6?'['+value+']':value)).hostname.replace(/^\[|\]$/g,'');
          if(v6 || ip===value)viewer=ip;
        }
      }
    }
  }catch{}
  return {viewer,payload:{found:true,item:{code,content_id,title,language,description,cover_url,
    query_type,route_mode:byCode?'code_exact':'published_clone',target_url:target.href}}};
}
