import {createHash} from 'node:crypto';
import {mkdirSync, readFileSync, readdirSync, realpathSync, writeFileSync} from 'node:fs';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';
import {Script} from 'node:vm';
import {makeOneLink} from './OneLink-302.mjs';
import {directTTLink, presetTT, previewTrack} from './tt-direct.mjs';

const fixture={
  a:['discover','7f5b4bf9f354b7fe71b97eef89c25b60557fe9977314b24de31c4bb50c8ae2b5'],
  b:['modern','92d7be5d9e5d7e18cf4eb3636d98ddf13e654355d3e2ce195f6ddfcb91896f63']
};
const bridgeHash='b6278f6fbcff38bd06ce1fcff4e848010a6ce126392e4f3cc8c4a1ca1b919a39';
const read=path=>readFileSync(path,'utf8');
const check=(condition,message)=>{if(!condition) throw Error(message);};
const verified=(file,expected)=>{
  const body=read(file);
  check(createHash('sha256').update(body).digest('hex')===expected,'Wrong source version: '+file);
  return body;
};
function replaceOne(text,from,to) {
  check(text.split(from).length===2,'Unexpected TT asset shape: '+from.slice(0,55));
  return text.replace(from,()=>to);
}

// Extract only public, common OneLink settings once. Do not deploy the reference
// page, its visitor information, cookies, content, ad identifiers or SDK.
export function ttSettings(source, html, expected) {
  const base=new URL(source);
  const path=base.pathname.match(/^\/ads\/(\d+)\/(\d+)\/view$/);
  check(path && base.origin==='https://www.dramawavew2a.com' && source===base.origin+base.pathname,'Unexpected source');
  const links=html.match(/<script\b[^>]*>\s*let\s+link\s*=\s*(\[.*?\])\s*;?\s*<\/script>/s);
  const sdk=html.match(/<script\b[^>]*\bsrc="(https:\/\/cdn\.usrgrow\.com\/js\/fb_tt_drama_campaign\.js\?[^"]+)"/);
  check(links && sdk,'Missing link settings');
  const pixel=new URL(sdk[1].replaceAll('&amp;','&')).searchParams.get('p');
  const {l,pid,sub5,stid,gld,lb,tp,aip,dl}=JSON.parse(links[1])[0];
  const link=new URL(l);
  const app=new URL(dl);
  check(app.protocol==='dramawave:' && app.host==='dramawave.app' &&
    app.searchParams.get('redirect')==='/detail?id='+expected,'Unresolved config sample');
  check(link.origin==='https://dramawave.onelink.me' && /^\/[\w-]+$/.test(link.pathname) &&
    !link.username && !link.password && !link.hash && [...link.searchParams.keys()].every(key=>
    ['is_retargeting','af_reengagement_window','af_inactivity_window','af_click_lookback'].includes(key)),'Unexpected template');
  check(String(sub5)===path[1] && String(stid)===path[2] && Number(tp)===0 &&
    pixel && /^[\w-]+$/.test(pixel) && pid && /^[\w.-]+$/.test(pid),'Wrong site settings');
  return {source,pixel,row:{l,pid,sub5,stid,gld,lb,tp,aip}};
}

export function compileTT(original,settings) {
  const begin=original.indexOf('  function track(event, fields = {}) {');
  const end=original.indexOf('  async function json(',begin);
  check(begin>0 && end>begin,'Unexpected analytics');
  const helpers=[makeOneLink,directTTLink,presetTT,previewTrack].map(fn=>fn.toString()).join('\n');
  const head=helpers+'\n  const track=previewTrack;\n  const settings='+JSON.stringify(settings)+';\n'+
    '  const entryParams=new URLSearchParams(location.search);\n';
  let code=original.slice(0,begin)+head+original.slice(end);
  code=replaceOne(code,'    return item;\n  }\n  function closeSuggest()',[
    '    return directTTLink(item,source,settings,entryParams,navigator.userAgent,page.viewer,Date.now());',
    '  }','  function closeSuggest()'].join('\n'));
  code=replaceOne(code,"  track('page_ready');",[
    "  track('page_ready');",'  const preset=presetTT(entryParams);',
    '  if (preset===null) status(copy.check || copy.empty);',
    '  else if (preset) {input.value=preset; submit(preset);}'].join('\n'));
  check(code.includes('rules.normalizeCodeResolvePayload(payload,q,source)') &&
    !/\/tt-landing\/event|\/ads\/lk|sendBeacon|ttq\(|fbq\(/.test(code),'Wrong reporting mode');
  new Script(code);
  return code;
}

export async function build(root,web,output,key,source,cid) {
  check(/^dw-[a-z0-9]{8}$/.test(key) && /^[\w-]{10,32}$/.test(cid),'Invalid preview arguments');
  check(/^https:\/\/www\.dramawavew2a\.com\/ads\/\d+\/\d+\/view$/.test(source),'Invalid origin');
  const site=new URL(source);
  site.searchParams.set('af_dp',cid);
  site.searchParams.set('af_channel','TT');
  const response=await fetch(site,{redirect:'error',signal:AbortSignal.timeout(10000),
    headers:{'User-Agent':'Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 Mobile Safari/537.36'}});
  check(response.ok,'Cannot read site settings');
  const settings=ttSettings(source,await response.text(),cid);
  const html=realpathSync(join(root,'current','html'));
  const bridge='/tt-drama-code-assets/tt-drama-code-search.'+bridgeHash.slice(0,12)+'.js';
  const guard=verified(join(web,bridge),bridgeHash);
  check(guard.includes(new URL(source).pathname) && guard.includes(new URL(source).origin),'TT site does not match the deployed resolver guard');
  mkdirSync(output,{recursive:true});
  for(const arm of ['a','b']) {
    const [type,hash]=fixture[arm];
    const file=type+'.'+hash.slice(0,16)+'.js';
    const bundle=compileTT(verified(join(root,'assets',file),hash),settings);
    writeFileSync(join(output,arm+'.js'),bundle);
    const pages=readdirSync(html).filter(n=>n.startsWith(arm+'-') && /^[a-z-]+\.html$/.test(n));
    check(pages.includes(arm+'-other.html') && pages.includes(arm+'-en.html'),'Missing fallback');
    for(const fileName of pages) {
      let text=read(join(html,fileName));
      check(text.includes('data-bridge="'+bridge+'"') && text.includes('data-arm="'+arm+'"'),'Mismatched HTML');
      text=replaceOne(text,'data-visit="__TT_VISIT__"','data-viewer="__TT_PREVIEW_IP__"');
      text=replaceOne(text,'/tt-discovery-assets/'+file,'/'+key+'/tt-'+arm+'.js');
      text=replaceOne(text,'</title>',' · OneLink test</title>');
      writeFileSync(join(output,fileName),text);
    }
    console.log('Verified',arm,pages.length,'pages');
  }
  console.log('Snapshot',html);
}
if(process.argv[1] && pathToFileURL(process.argv[1]).href===import.meta.url) await build(...process.argv.slice(2));
