// The W2A server chooses the app, OneLink origin, campaign and in-app route.
function makeOneLink(row, pixel, query, cookies, now) {
  if (!row || Number(row.tp) === 1) throw Error('Missing AppsFlyer data');
  const url = new URL(row.l);
  if (url.origin !== 'https://dramawave.onelink.me' || url.username || url.password ||
      !/^\/[\w-]+(?:\/[\w-]*)?$/.test(url.pathname)) throw Error('Invalid OneLink');

  const scheme = new URL(row.dl);
  const redirect = scheme.searchParams.get('redirect') || '';
  if (scheme.protocol !== 'dramawave:' || scheme.host !== 'dramawave.app' ||
      scheme.username || scheme.password || scheme.searchParams.getAll('redirect').length !== 1 ||
      !redirect.startsWith('/detail?')) throw Error('Invalid app route');
  const detail = new URLSearchParams(redirect.slice('/detail?'.length));
  const id = detail.get('id');
  const requested = query.get('af_dp');
  if (!id || !/^[A-Za-z0-9_-]+$/.test(id) || detail.getAll('id').length !== 1 ||
      (requested && requested !== id)) throw Error('Drama ID mismatch');

  function cookie(name) {
    const prefix = name + '=';
    const pair = cookies.split(';').map(v => v.trim()).find(v => v.startsWith(prefix));
    return pair ? pair.slice(prefix.length) : '';
  }
  function setValues(params, fields) {
    for (const key of Object.keys(fields)) {
      const value = fields[key];
      if (value != null && (value !== '' || !params.has(key))) params.set(key, String(value));
    }
  }
  const encode = params => params.toString().replace(/\+/g, '%20');
  const p = url.searchParams;
  const tt = Number(row.sub5) === 3;
  const sub1 = cookie(tt ? '_ttp' : '_fbp') || row.sub1 || p.get('af_sub1') || query.get('af_sub1') || '';
  const sub2 = (tt ? '' : cookie('_fbc')) || row.sub2 || p.get('af_sub2') || query.get('af_sub2') || '';
  const campaign = row.c || p.get('c') || query.get('c') || '';
  const campaignID = row.c_id || p.get('af_c_id') || query.get('af_c_id') || '';
  const adsetID = row.ads_id || p.get('af_adset_id') || query.get('af_adset_id') || '';
  const adID = row.ad_id || p.get('af_ad_id') || query.get('af_ad_id') || '';
  setValues(p, {
    pid:row.pid, c:campaign, af_c_id:campaignID, af_adset:row.adset || p.get('af_adset') || query.get('af_adset') || '',
    af_adset_id:adsetID, af_ad:row.ad || p.get('af_ad') || query.get('af_ad') || '', af_ad_id:adID,
    af_channel:row.cl || p.get('af_channel') || query.get('af_channel') || '', af_siteid:row.stid, af_sub_siteid:row.gld,
    af_sub1:sub1, af_sub2:sub2, af_sub3:row.sub3, af_sub4:row.sub4, af_sub5:row.sub5,
    af_click_lookback:row.lb, af_force_deeplink:'true'
  });
  if (row.aip) setValues(p, {
    af_ip:row.sub3, af_ua:row.sub4, af_os_version:row.ov, af_model:row.md
  });
  // Do not forward incoming redirect overrides, pixel IDs, pid or alternate schemes.
  query.forEach((value,key) => {
    if (/^(?:deep_link_sub(?:[1-9]|10)|fbclid|ttclid|gclid|gbraid|wbraid|utm_(?:source|medium|campaign|content|term|id)|af_keywords)$/.test(key)
        && value && !p.has(key)) p.set(key,value);
  });
  // Preserve episode and other backend route parameters. Encode each level once.
  setValues(detail, {
    pixel_id:pixel, dpsource:'W2A', timestamp:now, campaign_id:campaignID,
    adset_id:adsetID, ad_id:adID, fbp:sub1, fbc:sub2,
    channel:({0:'Facebook',1:'Google',3:'Tiktok'})[row.sub5] || p.get('af_channel'),
    af_site_id:row.stid, af_sub_site_id:row.gld, af_sub5:row.sub5, c:campaign
  });
  scheme.searchParams.set('redirect', '/detail?' + encode(detail));
  p.set('af_dp', scheme.href);
  p.set('deep_link_value', scheme.href);
  url.search = encode(p);
  return url.href;
}

// Called only after the existing TT bridge validated the resolver response.
// The input CID is a lookup key. Only the catalog result can select a route.
function directTTLink(item, source, config, entry, ua, ip, now) {
  const w2a = new URL(item.target_url);
  const q = w2a.searchParams;
  const id = item.content_id;
  if (w2a.origin + w2a.pathname !== config.source || w2a.username || w2a.password || w2a.hash ||
      !/^[\w-]{10,32}$/.test(id) || q.getAll('af_dp').length !== 1 || q.get('af_dp') !== id ||
      !q.get('c') || !q.get('af_c_id') ||
      q.get('af_channel') !== (item.query_type === 'code' ? 'TT' : source)) {
    throw Error('Mismatched TT route');
  }
  // Explicit content-ID entry. Never replace the attribution frozen on a published code
  // or transfer a manually supplied campaign to a different card.
  const manual = item.query_type === 'content_id' && source === 'Search' &&
    entry.getAll('af_dp').length === 1 && entry.get('af_dp') === id && !entry.has('code');
  for (const [key, value] of entry) {
    if (!value || value.length > 256 || entry.getAll(key).length !== 1 || /[\u0000-\u001f]/.test(value)) continue;
    const campaign = /^(?:c|af_c_id|af_ad(?:set)?(?:_id)?|af_channel)$/.test(key);
    const extra = /^(?:deep_link_sub(?:[1-9]|10)|ttclid|fbclid|gclid|gbraid|wbraid|utm_(?:source|medium|campaign|content|term|id)|af_keywords)$/.test(key);
    if ((manual && campaign) || extra) q.set(key,value);
  }
  const scheme = new URL('dramawave://dramawave.app');
  scheme.searchParams.set('redirect','/detail?id=' + id);
  const ios = ua.match(/(?:CPU (?:iPhone )?OS|iPhone OS) ([\d_]+)/i);
  const android = ua.match(/Android ([\d.]+)(?:;\s*(?:[a-z]{2}-[a-z]{2};\s*)?([^;)]+))?/i);
  const model = ios ? (/iPad/i.test(ua) ? 'ipad' : 'iphone') :
    (android && android[2] || '').split(' Build/')[0].trim();
  const row = {...config.row, dl:scheme.href, c:q.get('c'), c_id:q.get('af_c_id'),
    adset:q.get('af_adset'), ads_id:q.get('af_adset_id'), ad:q.get('af_ad'), ad_id:q.get('af_ad_id'),
    cl:q.get('af_channel'), sub3:/^[0-9a-f:.]{3,45}$/i.test(ip) ? ip : '', sub4:ua,
    ov:ios ? ios[1].replace(/_/g,'.') : (android && android[1] || ''), md:model};
  // Never forward AI-domain cookies to the destination.
  const target = makeOneLink(row,config.pixel,q,'',now);
  const link = new URL(target);
  const encoded = link.searchParams.get('af_dp');
  if (!encoded || encoded !== link.searchParams.get('deep_link_value') ||
      new URL(link).pathname !== new URL(config.row.l).pathname ||
      new URL(new URL(encoded).searchParams.get('redirect'),'https://dramawave.app').searchParams.get('id') !== id) {
    throw Error('Unexpected OneLink destination');
  }
  return Object.freeze({...item,target_url:target});
}

function presetTT(entry) {
  if (!entry.has('af_dp') && !entry.has('code')) return '';
  if (entry.getAll('af_dp').length + entry.getAll('code').length !== 1) return null;
  const code=entry.get('code');
  if (code !== null) return /^[a-z0-9]{4}$/i.test(code) ? code.toUpperCase() : null;
  const id=entry.get('af_dp');
  return /^[\w-]{10,32}$/.test(id) ? id : null;
}

function pinnedRoute(card,q,source,origin){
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
  return {found:true,item:{code,content_id,title,language,description,cover_url,
    query_type,route_mode:byCode?'code_exact':'published_clone',target_url:target.href}};
}
