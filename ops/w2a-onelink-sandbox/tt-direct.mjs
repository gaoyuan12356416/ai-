import {makeOneLink} from './OneLink-302.mjs';

// Called only after the existing TT bridge validated the resolver response.
// The input CID is a lookup key. Only the catalog result can select a route.
export function directTTLink(item, source, config, entry, ua, ip, now) {
  const w2a = new URL(item.target_url);
  const q = w2a.searchParams;
  const id = item.content_id;
  if (w2a.origin + w2a.pathname !== config.source || w2a.username || w2a.password || w2a.hash ||
      !/^[\w-]{10,32}$/.test(id) || q.getAll('af_dp').length !== 1 || q.get('af_dp') !== id ||
      !q.get('c') || !q.get('af_c_id') ||
      q.get('af_channel') !== (item.query_type === 'code' ? 'TT' : source)) {
    throw Error('Mismatched TT route');
  }
  // Optional phone fixture. Never replace the attribution frozen on a published code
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
  // No AI-domain account or marketing cookies on an isolated TT test.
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

// Store aggregate counts in this tab only. Never send a production analytics event.
export function previewTrack(event, fields={}) {
  const arm=document.documentElement.dataset.arm;
  const name='dw:tt-test:' + arm + ':' + event;
  try {sessionStorage.setItem(name, String((Number(sessionStorage.getItem(name)) || 0) + 1));} catch {}
  document.dispatchEvent(new CustomEvent('tt-preview-event',{detail:{arm,event,source:fields.source}}));
}

export function presetTT(entry) {
  if (!entry.has('af_dp') && !entry.has('code')) return '';
  if (entry.getAll('af_dp').length + entry.getAll('code').length !== 1) return null;
  const code=entry.get('code');
  if (code !== null) return /^[a-z0-9]{4}$/i.test(code) ? code.toUpperCase() : null;
  const id=entry.get('af_dp');
  return /^[\w-]{10,32}$/.test(id) ? id : null;
}
