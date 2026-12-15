// Build a new independent test release from the verified B snapshot, the
// episode bundle, its validator and two current, publicly resolvable titles.
import {readFileSync,writeFileSync,mkdirSync,readdirSync} from 'node:fs';
import {execFileSync} from 'node:child_process';
import {join} from 'node:path';
import {gzipSync} from 'node:zlib';
import {bundle,check,hash,once,publicCard,render} from './tt-fast.mjs';

const [snapshot,previous,bridge,publicDir,key,revision,...pairs]=process.argv.slice(2);
const read=f=>readFileSync(f,'utf8');
check(/^[0-9a-f]{40}$/.test(revision) && /^dw-[a-z0-9]{8}$/.test(key) &&
  /^\/mnt\/data-disk\/w2a-tt-direct\/[a-f0-9]{40}\/public$/.test(publicDir),'Check release paths');
const guard=read(bridge);
const source=read(previous);
const js=bundle(source,guard);
const site=JSON.parse(source.match(/const episode=createEpisodePlayer\(\$,video,([^\n]+)\);/)[1]);
check(pairs.length===2 && pairs.every((p,i)=>p===site.codes[i]+'='+site.ids[i]),'Verify package mapping');
const edge=join(publicDir,'edge');
mkdirSync(edge,{recursive:true});
const covers=[];
for(const [i,code] of site.codes.entries()){
  check(/^[A-Z0-9]{4}$/.test(code),'Invalid code');
  const res=await fetch('http://127.0.0.1:8787/api/public/tt-code/resolve?query='+code+'&source=Search',
    {redirect:'error',signal:AbortSignal.timeout(8000)});
  check(res.ok,'Live TT lookup failed');
  const data=await res.json();
  const url=new URL(data.item.cover_url);
  check(data.item.content_id===site.ids[i] && data.item.code===code &&
    url.origin==='https://cdn.usrgrow.com' && !url.search && !url.hash && !url.username && !url.password &&
    url.pathname.endsWith('.jpg'),'Unexpected public poster');
  // Publish a standard mobile rendition of the original poster, not a frame from the episode.
  const jpg=execFileSync('curl',['--proto','=https','-fsS','--max-time','12','--retry','2',url.href],{maxBuffer:2**21});
  check(jpg[0]===255 && jpg[1]===216,'Poster not JPEG');
  const webp=execFileSync('ffmpeg',['-nostdin','-v','error','-threads','1','-f','mjpeg','-i','pipe:0',
    '-frames:v','1','-vf','scale=480:-2:flags=lanczos,format=yuv420p','-c:v','libwebp',
    '-quality','68','-compression_level','5','-f','webp','pipe:1'],{input:jpg});
  check(webp.toString('ascii',8,12)==='WEBP' && webp.length<90000,'Check web poster');
  writeFileSync(join(edge,code+'.webp'),webp);
  const avifPath=join(edge,code+'.avif');
  execFileSync('ffmpeg',['-nostdin','-v','error','-threads','1','-f','mjpeg','-i','pipe:0',
    '-frames:v','1','-vf','scale=400:-2:flags=lanczos,format=yuv420p','-c:v','libaom-av1',
    '-threads','2','-still-picture','1','-cpu-used','5','-crf','36','-b:v','0','-f','avif','-y',avifPath],{input:jpg});
  const avif=readFileSync(avifPath);
  check(avif.toString('ascii',4,12)==='ftypavif' && avif.length<webp.length,'Check mobile AVIF');
  covers.push({code,data,digest:hash(webp),avif:hash(avif)});
  console.log(code,'poster bytes',jpg.length,webp.length,avif.length);
}
const zh=read(join(snapshot,'b-zh-hans.html'));
const stamp=hash(revision+hash(js)+hash(zh)+JSON.stringify(covers)).slice(0,16);
const prefix='/tt-discovery-assets/tt-fast/'+stamp+'/';
const cards=covers.map(({code,data},i)=>publicCard(guard,data,code,site.ids[i],prefix+code+'.webp'));
for(const card of cards){
  const html=render(zh,js,key,card,true);
  writeFileSync(join(edge,card.code+'.html'),html);
  console.log(card.code,'shared gzip',gzipSync(html).length);
}
const files=readdirSync(snapshot).filter(name=>/^b-[a-z-]+\.html$/.test(name));
check(files.includes('b-other.html') && files.includes('b-en.html') && files.includes('b-zh-hans.html'),'Missing fallback');
for(const f of files){
  const html=read(join(snapshot,f));
  for(const card of [null,...cards]){
    writeFileSync(join(publicDir,(card?card.code+'-':'')+f),render(html,js,key,card));
  }
}

const original=read('previous.conf');
const start=original.indexOf('location = /'+key+'/tt {');
const end=original.indexOf('location = /'+key+'/tt-b.js {');
check(start>0 && end>start,'Check B location');
let main=original.slice(start,end);
main=once(main,'root '+snapshot+';','root '+publicDir+';');
main=once(main,'try_files /b-$tt_discovery_lang.html /b-other.html =503;',
  'try_files /$tt_pilot_variant-$tt_discovery_lang.html /$tt_pilot_variant-other.html =503;');
main=once(main,'add_header Link $tt_episode_pilot_link;','ssi on;\n    gzip_comp_level 6;');
main=once(main,"script-src 'self';","script-src 'self' 'sha256-"+hash(js,'base64')+"';");
const csp=main.match(/add_header Content-Security-Policy [^\n]+/)[0];
const extra=read(new URL('./tt-fast.nginx.in',import.meta.url)).replaceAll('@PREFIX@',prefix)
  .replaceAll('@PUBLIC@',publicDir).replaceAll('@KEY@',key).replaceAll('@CSP@',csp);
check(!/@[A-Z]+@/.test(extra),'Unexpanded template');
writeFileSync('current.conf',original.slice(0,start)+main+original.slice(end)+'\n'+extra+'\n',{mode:0o600});
writeFileSync('pilot.map',['map $arg_code $tt_pilot_variant {','    default b;',
  ...cards.map(({code})=>'    '+code+' '+code+'-b;'),'}',''].join('\n'),{mode:0o600});
writeFileSync('prefix',prefix+'\n',{mode:0o600});
console.log('Private locales',files.length,'static path',prefix);
