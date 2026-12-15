import {test} from 'node:test';
import assert from 'node:assert/strict';
import {fastEntry} from './tt-fast-browser.mjs';
import {guardSource,render} from './tt-fast.mjs';

const key='dw-00000000';
const html='<html data-arm="b" data-viewer="__TT_PREVIEW_IP__"><style></style>'+
  '<link rel="preload" as="image" href="/hero.avif"><script defer fetchpriority="high" src="/'+key+'/tt-b.js"></script>'+
  '<section id="home"><picture><source srcset="/a"><img src="/b"></picture></section></body>';
const card={code:'TEST',content_id:'sampleId01',poster:'/pic.webp',title:'</script><!--# echo var="x" -->'};
test('Public entry has no personal data, no live target and no eager home assets',()=>{
  const s=render(html,'void 0',key,card,true);
  assert.match(s,/data-lookup="\/dw-00000000\/tt-lookup"/);
  assert.doesNotMatch(s,/data-viewer|<!--#|__TT_| src=| srcset=/);
  assert.match(s,/href="\/pic.avif"/);
  assert.throws(()=>render(html,'void 0',key,{...card,target_url:'bad'},true));
  assert.throws(()=>guardSource('changed'));
});
test('Only a fixed, escaped resolver include is allowed in the private variants',()=>{
  const s=render(html,'void 0',key,card,false);
  assert.match(s,/__TT_PREVIEW_IP__/);
  assert.equal((s.match(/<!--#/g)||[]).length,2);
  assert.match(s,/query=TEST&source=Search/);
  assert.match(s,/encoding="entity"/);
  assert.throws(()=>render(html,'void 0',key,{...card,code:'ABCD&extra'}));
  assert.doesNotMatch(render(html,'void 0',key),/<!--#|pilotSeed/);
});
test('A fresh embedded response is used once and only for a matching Search code',async()=>{
  const payload={found:true,item:{code:'TEST'}};
  const fake=id=>id==='pilotSeed'?{textContent:JSON.stringify(card)}:
    {textContent:JSON.stringify(payload),remove(){}};
  const f=fastEntry(fake,{},new URLSearchParams(),{});
  const start=f.take('TEST','Search');
  assert.deepEqual(start,card);
  assert.equal(f.take('TEST','Search'),null);
  assert.deepEqual(await f.lookup('TEST','Search',null,start),payload);
  assert.equal(fastEntry(fake,{},new URLSearchParams(),{}).take('TEST','Featured'),null);
});
test('Cached public card never overrides a supplied input or missing viewer',async t=>{
  const entry=new URLSearchParams('af_dp=sampleId02');
  const page={lookup:'/preview/tt-lookup'};
  const f=fastEntry(()=>({textContent:JSON.stringify(card)}),page,entry,{});
  assert.equal(entry.has('code'),false);
  assert.equal(f.take('sampleId02','Search'),null);
  t.mock.method(globalThis,'fetch',async(path,options)=>{
    assert.equal(options.credentials,'omit');assert.equal(options.cache,'no-store');
    return new Response('{}');
  });
  await assert.rejects(f.lookup('sampleId02','Search'),/Missing request/);
});
