/**
 * Node.js 18+，无第三方依赖。该文件供服务端使用，W2A 模板上传只用 HTML 或 ZIP。
 *
 * 运行 node OneLink-302.mjs links.json
 * 默认监听 127.0.0.1:8787。可用 PORT 修改端口。公网入口通过自己的 HTTPS 域名反代。
 *
 * links.json 每个短码对应一条已配好的 OneLink，示意如下。
 * { "demo": "https://dramawave.onelink.me/TEMPLATE?pid=SOURCE&af_dp=dramawave%3A%2F%2Fdramawave.app%3Fredirect%3D%252Fdetail%253Fid%253DCONTENT_ID" }
 * 将示例值换成正式链接。不要把某个访客的 IP、Cookie 或设备信息存进共享短链。
 * GET /demo?c=summer&af_c_id=test 会返回 302 和目标地址。短码表的已有参数优先。
 * 已有 W2A 服务也可直接调用 redirectFromW2A(req,res,data)，data 为逐次请求生成的模板数据。
 */
import { createServer } from 'node:http';
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

// The W2A server chooses the app, OneLink origin, campaign and in-app route.
export function makeOneLink(row, pixel, query, cookies, now) {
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

function send(res, status, location) {
  res.setHeader('Cache-Control', 'private, no-store');
  res.setHeader('Referrer-Policy', 'no-referrer');
  res.setHeader('X-Robots-Tag', 'noindex, nofollow');
  if (location) res.setHeader('Location', location);
  res.writeHead(status, {'Content-Length':'0'});
  res.end();
}

export function redirectFromW2A(req, res, data) {
  if (req.method !== 'GET' && req.method !== 'HEAD') return send(res,405);
  try {
    const id = data.apps?.[0]?.AppId;
    const row = id == null ? data.linkes[0] : data.linkes.find(r => String(r.d) === String(id));
    const query = new URL(req.url, 'http://localhost').searchParams;
    const target = makeOneLink(row, data.landing?.PixelId, query, req.headers.cookie || '', Date.now());
    return send(res, 302, target);
  } catch (_) {
    return send(res, 400);
  }
}

// Short codes resolve only to operator-configured OneLinks. No user-specified redirect URL.
function configuredLink(value) {
  if (typeof value !== 'string') throw Error('Expected a OneLink URL');
  const url = new URL(value);
  if (url.origin !== 'https://dramawave.onelink.me' || url.username || url.password ||
      !/^\/[\w-]+(?:\/[\w-]*)?$/.test(url.pathname)) throw Error('Invalid OneLink URL');
  const p = url.searchParams;
  if (!p.get('deep_link_value') && p.get('af_dp')) p.set('deep_link_value',p.get('af_dp'));
  if (!p.get('af_dp') && p.get('deep_link_value')?.startsWith('dramawave://dramawave.app?')) {
    p.set('af_dp',p.get('deep_link_value'));
  }
  if (p.get('af_dp')) p.set('af_force_deeplink','true');
  return url.href;
}

export function shortLinkServer(links) {
  const targets = new Map(Object.entries(links).map(([code,url]) => {
    if (!/^[a-zA-Z0-9_-]+$/.test(code)) throw Error('Invalid short code');
    return [code,configuredLink(url)];
  }));
  return createServer((req,res) => {
    if (req.method !== 'GET' && req.method !== 'HEAD') return send(res,405);
    try {
      const request = new URL(req.url, 'http://localhost');
      const code = request.pathname.slice(1);
      if (!targets.has(code)) return send(res,404);
      const target = new URL(targets.get(code));
      const p = target.searchParams;
      if (request.searchParams.has('af_dp')) {
        const fixed = new URL(p.get('af_dp')).searchParams.get('redirect');
        const id = new URL(fixed,'https://dramawave.app').searchParams.get('id');
        if (!id || id !== request.searchParams.get('af_dp')) return send(res,400);
      }
      for (const [key,value] of request.searchParams) {
        if (/^(?:c|af_c_id|af_adset(?:_id)?|af_ad(?:_id)?|af_channel|af_sub[1-5]|af_keywords|deep_link_sub(?:[1-9]|10)|fbclid|ttclid|gclid|gbraid|wbraid|utm_(?:source|medium|campaign|content|term|id))$/.test(key)
            && value && !p.get(key)) p.set(key,value);
      }
      target.search = p.toString().replace(/\+/g,'%20');
      send(res,302,target.href);
    } catch (_) { send(res,400); }
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  if (!process.argv[2]) throw Error('Usage: node OneLink-302.mjs links.json');
  const config = JSON.parse(readFileSync(process.argv[2],'utf8').replace(/^\uFEFF/,''));
  const server = shortLinkServer(config);
  server.listen(Number(process.env.PORT || 8787),'127.0.0.1', () => {
    console.log('OneLink 302 listening on 127.0.0.1:' + server.address().port);
  });
}
