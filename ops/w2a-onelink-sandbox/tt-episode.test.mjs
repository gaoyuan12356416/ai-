import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,mkdirSync,writeFileSync,rmSync,unlinkSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {attachEpisodes,checkPackage,warmHeaders} from './tt-episode-build.mjs';

test('Attach only to the expected, validated B interface',()=>{
  const body=[
    '  function clearVideo(){','  }',
    "    showSheet('movie',copy.preview);",
    '    video.src=config.clips[item.content_id];',
    '    {',
    "    $('preview').hidden=!config.clips[item.content_id];",
    '    }','    opened=false;','    if(sheet.open)close();',
    "    track('attempt',fields);",'  return {show,back,results};'
  ].join('\n');
  const original='function example(){\n'+body+'\n}';
  const site={base:'/tt-discovery-assets/tt-vod/00000000000000000000/',ids:['samplecid1','samplecid2'],codes:['SMP1','SMP2']};
  const output=attachEpisodes(original,site);
  assert.ok(output.includes('episode.prepare(item.content_id)'));
  assert.ok(output.includes('episode.open(item.content_id)'));
  assert.ok(output.includes('detail.warm(q)'));
  assert.ok(warmHeaders(site).includes('/samplecid1/360/s0000.ts'));
  assert.match(warmHeaders(site),/^map \$arg_code \$tt_episode_pilot_link \{/);
  assert.doesNotMatch(warmHeaders(site),/if \(/);
  assert.throws(()=>attachEpisodes(original,{...site,codes:['SMP1','SMP1']}));
  assert.ok(output.includes('video.src=config.clips[item.content_id]'));
  assert.throws(()=>attachEpisodes(original,{...site,base:'https://example.com/'}));
  assert.throws(()=>attachEpisodes(original,{...site,base:'/dw-00000000/tt-vod/00000000000000000000/'}));
  assert.throws(()=>attachEpisodes(original,{...site,ids:['samplecid1','samplecid1']}));
  assert.throws(()=>attachEpisodes(original.replace('showSheet','showOther'),site));
});

test('Missing files and mismatched variant boundaries stop activation',t=>{
  const root=mkdtempSync(join(tmpdir(),'tt-pilot-'));
  t.after(()=>rmSync(root,{recursive:true,force:true}));
  const files=['360','540','720'];
  writeFileSync(join(root,'master.m3u8'),files.map(p=>p+'/stream.m3u8').join('\n'));
  writeFileSync(join(root,'mobile.mp4'),'fallback');
  const stream='#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXTINF:2,\ns0000.ts\n#EXTINF:1.5,\ns0001.ts\n#EXT-X-ENDLIST';
  for(const name of files){
    mkdirSync(join(root,name));
    writeFileSync(join(root,name,'stream.m3u8'),stream);
    for(const part of ['s0000.ts','s0001.ts']) writeFileSync(join(root,name,part),'media');
  }
  assert.equal(checkPackage(root),3.5);
  writeFileSync(join(root,'540/stream.m3u8'),stream.replace('1.5','1.4'));
  assert.throws(()=>checkPackage(root),/boundaries/);
  unlinkSync(join(root,'360/s0000.ts'));
  assert.throws(()=>checkPackage(root),/segment/);
});
