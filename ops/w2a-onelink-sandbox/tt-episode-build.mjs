import {createHash} from 'node:crypto';
import {readFileSync,writeFileSync,existsSync} from 'node:fs';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';
import {Script} from 'node:vm';
import {createEpisodePlayer} from './tt-episode.mjs';

function check(value,label){if(!value)throw Error(label);}
function once(text,from,to){
  check(text.split(from).length===2,'Check layout code for '+from.slice(0,42));
  return text.replace(from,()=>to);
}

export function attachEpisodes(source,site){
  check(/^\/tt-discovery-assets\/tt-vod\/[\da-f]{20}\/$/.test(site.base),'Invalid episode base');
  check(site.ids.length===2 && new Set(site.ids).size===2 &&
    site.ids.every(id=>/^[A-Za-z0-9_-]{10,32}$/.test(id)),'Select two resolved dramas');
  check(site.codes.length===2 && new Set(site.codes).size===2 &&
    site.codes.every(code=>/^[A-Z0-9]{4}$/.test(code)),'Verify both exact codes');
  let s=once(source,'  function clearVideo(){',[
    createEpisodePlayer.toString(),
    '  const episode=createEpisodePlayer($,video,'+JSON.stringify(site)+');',
    '  function clearVideo(){',
    '    episode.clear();'
  ].join('\n'));
  s=once(s,"    showSheet('movie',copy.preview);",[
    '    const full=episode.supports(item.content_id);',
    "    showSheet('movie',full?episode.title:copy.preview);"
  ].join('\n'));
  s=once(s,'    video.src=config.clips[item.content_id];',[
    '    if(full){episode.open(item.content_id);return;}',
    '    video.src=config.clips[item.content_id];'
  ].join('\n'));
  s=once(s,"    $('preview').hidden=!config.clips[item.content_id];",[
    '    const full=episode.supports(item.content_id);',
    "    $('preview').querySelector('span').textContent=full?episode.label:copy.preview;",
    "    $('preview').hidden=!(full||config.clips[item.content_id]);",
    '    episode.prepare(item.content_id);'
  ].join('\n'));
  s=once(s,'    opened=false;\n    if(sheet.open)close();', '    episode.clear();\n    opened=false;\n    if(sheet.open)close();');
  // Speculative reads are restricted to these two public test fixtures.
  // Showing the episode and assigning the CTA still require a validated response.
  s=once(s,'  return {show,back,results};','  return {show,back,results,warm:episode.warm};');
  s=once(s,"    track('attempt',fields);","    track('attempt',fields);\n    detail.warm(q);");
  new Script(s);
  return s;
}

export function warmHeaders({ids,codes,base}){
  // A location-level "if" can prevent try_files from selecting a localized page.
  // Evaluate this map only when the isolated preview emits its Link header.
  const lines=['map $arg_code $tt_episode_pilot_link {','    default "";'];
  for(const [i,code] of codes.entries()){
    const path=base+ids[i]+'/';
    const hints=['<'+base+'hls.light.min.js>; rel=preload; as=script'];
    for(const f of ['master.m3u8','360/stream.m3u8','360/s0000.ts']){
      hints.push('<'+path+f+'>; rel=preload; as=fetch; crossorigin=anonymous');
    }
    lines.push('    '+code+' "'+hints.join(', ')+'";');
  }
  lines.push('}');
  return lines.join('\n')+'\n';
}

export function checkPackage(dir){
  const master=readFileSync(join(dir,'master.m3u8'),'utf8');
  const files=master.split(/\r?\n/).filter(l=>l && !l.startsWith('#'));
  check(files.join(',')==='360/stream.m3u8,540/stream.m3u8,720/stream.m3u8','Missing resolution');
  let aligned;
  for(const file of files){
    const list=readFileSync(join(dir,file),'utf8');
    check(list.includes('#EXT-X-ENDLIST') && list.includes('#EXT-X-PLAYLIST-TYPE:VOD'),'Not a complete episode');
    const parts=Array.from(list.matchAll(/#EXTINF:([\d.]+),\s*(s\d{4}\.ts)/g));
    check(parts.length>=2 && parts.every(([,sec,name],idx)=>Number(sec)>0 &&
      Number(sec)<=2.05 && name==='s'+String(idx).padStart(4,'0')+'.ts' &&
      existsSync(join(dir,file.split('/')[0],name))),'Missing segment');
    const timeline=parts.map(([,sec])=>Number(sec));
    check(!aligned || JSON.stringify(timeline)===JSON.stringify(aligned),'GOP boundaries differ');
    aligned=timeline;
  }
  check(existsSync(join(dir,'mobile.mp4')),'Missing fallback');
  return aligned.reduce((a,b)=>a+b,0);
}

if(process.argv[1] && import.meta.url===pathToFileURL(process.argv[1]).href){
  const [current,dest,base,vod,headers,...pairs]=process.argv.slice(2);
  const ids=pairs.map(pair=>pair.split('=')[1]);
  const codes=pairs.map(pair=>pair.split('=')[0]);
  const old=readFileSync(current,'utf8');
  const source=attachEpisodes(old,{base,ids,codes});
  for(const id of ids)console.log(id,checkPackage(join(vod,id)).toFixed(3));
  for(const [name,digest] of [
    ['hls.light.min.js','f7e2119b620b9e46b765e9fb85c4ef8a6295b07cf29b87907425103d76518a7f'],
    ['LICENSE.txt','ca8773cf798c7ed997d4dd7c8e23c348699f8d5b7462636694cc14de6cda12db']
  ]){
    check(createHash('sha256').update(readFileSync(join(vod,name))).digest('hex')===digest,'Verify hls.js 1.7.5 distribution');
  }
  writeFileSync(dest,source);
  writeFileSync(headers,warmHeaders({base,ids,codes}));
}
