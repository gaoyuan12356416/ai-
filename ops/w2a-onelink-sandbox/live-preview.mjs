import {createServer} from 'node:http';
import {readFileSync} from 'node:fs';
import {isIP} from 'node:net';
import {pathToFileURL} from 'node:url';
import {redirectFromW2A} from './OneLink-302.mjs';

// The upstream is operator-configured. Only its public data is read, never its scripts.
const inputs = ['af_dp','c','af_c_id','af_adset','af_adset_id','af_ad','af_ad_id','af_channel',
  'af_keywords','ttclid','fbclid','gclid','gbraid','wbraid'];
const sourcePage = readFileSync(new URL('./OneLink-Redirect.html',import.meta.url),'utf8').replaceAll('\r\n','\n');
const start = sourcePage.indexOf('  <script>\n  (function ()');
const report = sourcePage.indexOf('      // Keep the same-origin',start);
const jump = sourcePage.indexOf('      window.location.replace(target)',report);
if (start<0 || report<=start || jump<=report) throw Error('Unexpected W2A template');
// Use the production route builder. Omit the advertising pixel and W2A write on the test host.
const script = sourcePage.slice(start,report)+sourcePage.slice(jump);

function webPage(row,pixel) {
  const json = JSON.stringify([row]).replace(/[<>&\u2028\u2029]/g, c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'));
  return '<!doctype html><html><head><meta charset="utf-8"><title>DramaWave</title>'+
    '<meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="data:,">'+
    '<meta id="w2a" data-app="'+row.d+'" data-pixel="'+pixel+'">'+
    '<script>let link='+json+'</script>\n'+script;
}

function plain(res,status,message) {
  res.writeHead(status,{'Content-Type':'text/plain; charset=utf-8'});
  res.end(message);
}

export function preview(base,load=fetch) {
  const origin=new URL(base);
  if (origin.origin!=='https://www.dramawavew2a.com' || !/^\/ads\/0\/\d+\/view$/.test(origin.pathname) ||
      origin.username || origin.password || origin.search || origin.hash) throw Error('Invalid source page');

  return createServer(async (req,res)=>{
    res.setHeader('Cache-Control','private, no-store');
    res.setHeader('Referrer-Policy','no-referrer');
    res.setHeader('X-Robots-Tag','noindex, nofollow');
    res.setHeader('X-Content-Type-Options','nosniff');
    try {
      if (req.method!=='GET' && req.method!=='HEAD') return plain(res,405,'GET only');
      const {pathname,searchParams:q}=new URL(req.url,'http://localhost');
      if (pathname==='/health') return plain(res,200,'ok');
      if (pathname!=='/go' && pathname!=='/web') return plain(res,404,'Not found');
      const requested=q.get('af_dp');
      if (q.getAll('af_dp').length>1 || (requested!==null && !/^[A-Za-z0-9_-]+$/.test(requested))) {
        return plain(res,400,'af_dp must be one content ID');
      }
      const source=new URL(origin);
      for (const key of inputs) if(q.has(key)) source.searchParams.set(key,q.get(key));
      const userAgent=req.headers['user-agent'] || 'Mozilla/5.0';
      const upstream=await load(source,{
        headers:{'User-Agent':userAgent,'Accept-Language':req.headers['accept-language']||'en','Cache-Control':'no-cache'},
        signal:AbortSignal.timeout(5000),redirect:'error'
      });
      if (!upstream.ok) throw Error('source unavailable');
      const text=await upstream.text();
      const linkBlock=text.match(/<script\b[^>]*>\s*let\s+link\s*=\s*(\[.*?\])\s*;?\s*<\/script>/s);
      const sdk=text.match(/<script\b[^>]*\bsrc="(https:\/\/cdn\.usrgrow\.com\/js\/fb_tt_drama_campaign\.js\?[^"]+)"/);
      if(!linkBlock || !sdk) throw Error('source format');
      const pixel=new URL(sdk[1].replaceAll('&amp;','&')).searchParams.get('p');
      const row=JSON.parse(linkBlock[1])[0];
      if(!row || !/^\d+$/.test(String(row.d)) || !pixel || !/^[\w-]+$/.test(pixel) ||
         new URL(row.l).origin!=='https://dramawave.onelink.me' || Number(row.tp)===1) throw Error('source data');
      const app=new URL(row.dl);
      const detail=new URL(app.searchParams.get('redirect'),'https://dramawave.app');
      const id=detail.searchParams.get('id');
      if(app.protocol!=='dramawave:' || app.host!=='dramawave.app' || detail.pathname!=='/detail' || !id) throw Error('route');
      if(requested && requested!==id) return plain(res,404,'Unresolved drama ID. Check af_dp.');
      // Use the viewer's context, not the AI server egress IP that the origin sees.
      const viewer=req.headers['x-real-ip'];
      row.sub3=isIP(viewer||'') ? viewer : '';
      row.sub4=userAgent;
      delete row.episode_1;
      delete row.labels;
      delete row.langs;
      if(pathname==='/go') return redirectFromW2A(req,res,{linkes:[row],landing:{PixelId:pixel}});
      res.writeHead(200,{'Content-Type':'text/html; charset=utf-8',
        'Content-Security-Policy':"default-src 'none'; script-src 'unsafe-inline'; img-src data:; base-uri 'none'; frame-ancestors 'none'"});
      res.end(webPage(row,pixel));
    } catch (e) {
      if(!res.headersSent) plain(res,e.name==='TimeoutError'?504:502,'W2A is temporarily unavailable. Please retry.');
      else res.end();
    }
  });
}
if(process.argv[1] && import.meta.url===pathToFileURL(process.argv[1]).href) {
  preview(process.env.W2A_SOURCE).listen(Number(process.env.PORT||19386),'127.0.0.1');
}
