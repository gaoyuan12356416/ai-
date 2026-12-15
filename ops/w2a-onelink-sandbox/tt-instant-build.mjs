import {readFileSync,writeFileSync,mkdirSync} from 'node:fs';
import {join} from 'node:path';
import {runInNewContext} from 'node:vm';
import {pathToFileURL} from 'node:url';
import {bundle,check,hash,once,publicCard,guardSource,render} from './tt-fast.mjs';
import {publicRoute,pinnedRoute} from './tt-pinned.mjs';

export function pinCard(guard,code,id,byCode,byId,poster) {
  const validate=runInNewContext(guardSource(guard),{URL});
  const card=publicCard(guard,byCode,code,id,poster);
  card.routes={};
  for(const [q,kind,raw] of [[code,'code',byCode],[id,'content_id',byId]]){
    const item=validate(raw,q,'Search');
    const original=new URL(item.target_url);
    card.routes[kind]=publicRoute(item,card,kind);
    const {payload}=pinnedRoute(card,q,'Search',original.origin+original.pathname,null);
    const rebuilt=validate(payload,q,'Search');
    const params=new URL(rebuilt.target_url).searchParams;
    for(const [key,value] of original.searchParams)check(params.get(key)===value,'Attribution changed');
  }
  return card;
}

const read=f=>readFileSync(f,'utf8');
async function resolve(query){
  const url=new URL('http://127.0.0.1:8787/api/public/tt-code/resolve');
  url.search=new URLSearchParams({query,source:'Search'});
  const r=await fetch(url,{signal:AbortSignal.timeout(8000),redirect:'error'});
  check(r.ok,'Check live pinned resolution');
  return r.json();
}
if(process.argv[1] && import.meta.url===pathToFileURL(process.argv[1]).href){
  const [snapshot,previous,bridge,publicDir,key,revision,oldDir]=process.argv.slice(2);
  const safe=/^\/mnt\/data-disk\/w2a-tt-direct\/[0-9a-f]{40}\/public$/;
  check(safe.test(publicDir) && safe.test(oldDir) && oldDir!==publicDir &&
    /^[a-f0-9]{40}$/.test(revision) && /^dw-[a-z0-9]{8}$/.test(key),'Verify deployment paths');
  const guard=read(bridge),source=read(previous),js=bundle(source,guard);
  const site=JSON.parse(source.match(/const episode=createEpisodePlayer\(\$,video,([^\n]+)\);/)[1]);
  const original=read('previous.conf');
  const oldPrefix=read('previous.prefix').trim();
  check(/^\/tt-discovery-assets\/tt-fast\/[0-9a-f]{16}\/$/.test(oldPrefix),'Check prior poster directory');
  check(site.codes.join(',')==='10P8,O2S9' && site.ids.join(',')==='ITWJz5kGua,vR9TFN2V6R','Wrong pilot pair');
  const files=[];
  const zh=read(join(snapshot,'b-zh-hans.html'));
  for(const [i,code] of site.codes.entries()){
    const id=site.ids[i];
    const card=pinCard(guard,code,id,await resolve(code),await resolve(id),oldPrefix+code+'.webp');
    const old=JSON.parse(read(join(oldDir,'edge',code+'.html')).match(/id="pilotSeed">(.+?)<\/script>/)[1]);
    check(old.content_id===id && old.cover_url===card.cover_url && old.poster===card.poster,'Changed poster or identity');
    const text=render(zh,js,key,card,true);
    files.push([code,text]);
  }
  const prefix='/tt-discovery-assets/tt-fast/'+hash(revision+JSON.stringify(files)).slice(0,16)+'/';
  check(!original.includes(prefix),'Route already exists');
  mkdirSync(join(publicDir,'edge'),{recursive:true});
  for(const [code,text] of files)writeFileSync(join(publicDir,'edge',code+'.html'),text);
  const csp=original.split('location ^~ '+oldPrefix+' {')[1].match(/add_header Content-Security-Policy [^\n]+/)[0];
  const attr=csp.match(/'sha256-[a-zA-Z0-9+/=]+'/)[0];
  const policy=once(csp,attr,"'sha256-"+hash(js,'base64')+"'");
  const template=read(new URL('./tt-fast.nginx.in',import.meta.url));
  const extra=template.slice(template.indexOf('location ^~'),template.indexOf('\n# Same public resolver'))
    .replaceAll('@PREFIX@',prefix).replaceAll('@PUBLIC@',publicDir).replaceAll('@CSP@',policy)
    .replace('public, max-age=3600,','public, max-age=0,')
    .replace('    access_log off;', '    access_log off;\n    add_header Cross-Origin-Resource-Policy "same-origin" always;');
  check(extra.startsWith('location ^~ '+prefix) && !extra.includes('proxy_pass') &&
    extra.includes('Cross-Origin-Resource-Policy') && !/@[A-Z]+@/.test(extra),'Unknown test location');
  writeFileSync('current.conf',original+'\n'+extra+'\n',{mode:0o600});
  writeFileSync('prefix',prefix+'\n',{mode:0o600});
  console.log('Two exact test pages ready',prefix);
}
