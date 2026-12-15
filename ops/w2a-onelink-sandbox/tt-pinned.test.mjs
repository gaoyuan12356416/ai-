import {test} from 'node:test';
import assert from 'node:assert/strict';
import {pinnedRoute,publicRoute} from './tt-pinned.mjs';
import {directTTLink} from './tt-direct.mjs';
import {fastEntry} from './tt-fast-browser.mjs';
const id='exampleId7';
const cfg={source:'https://www.dramawavew2a.com/ads/90/77/view',pixel:'example',
  row:{l:'https://dramawave.onelink.me/demo',pid:'demo',sub5:'90',stid:'77',aip:true}};
const sample=(kind,channel)=>({content_id:id,query_type:kind,route_mode:kind==='code'?'code_exact':'published_clone',
  target_url:cfg.source+'?af_dp='+id+'&c=A%2BB&af_c_id=0001&af_adset=A&af_adset_id=12&af_ad=Test&af_ad_id=34&af_channel='+channel});
const card={content_id:id,code:'AB12',routes:{}};
card.routes.code=publicRoute(sample('code','TT'),card,'code');
card.routes.content_id=publicRoute(sample('content_id','Search'),card,'content_id');
const perf=(...addrs)=>({getEntriesByType:()=>[{serverTiming:addrs.map(description=>({name:'ttviewer',description}))}]});
test('Only approved public fields survive pinning',()=>{
  assert.equal(Object.keys(card.routes.code).length,7);
  assert.equal(card.routes.code.c,'A+B');
  const f=sample('code','TT');
  for(const suffix of ['&ttclid=customer','&af_ip=192.0.2.1','&af_dp=other','&af_channel=TT'])
    assert.throws(()=>publicRoute({...f,target_url:f.target_url+suffix},card,'code'));
  assert.throws(()=>publicRoute({...f,content_id:'wrongId123'},card,'code'));
  assert.throws(()=>publicRoute(sample('code','Search'),card,'code'));
  assert.throws(()=>pinnedRoute(card,'AB12','Featured',cfg.source,perf()));
  assert.throws(()=>pinnedRoute(card,'ZZ99','Search',cfg.source,perf()));
});
test('A single trusted navigation metric supplies only this request’s IP',()=>{
  const viewer=(...v)=>pinnedRoute(card,'AB12','Search',cfg.source,perf(...v)).viewer;
  assert.equal(viewer('192.0.2.21'),'192.0.2.21');
  assert.equal(viewer('2001:db8::9'),'2001:db8::9');
  for(const bad of [[],[''],['192.0.2.1','192.0.2.2'],['x'],['999.9.9.9'],['1:9'],['192.0.2.1:80']])
    assert.equal(viewer(...bad),undefined);
});
test('Both pinned forms generate the right direct link even with all HTTP blocked',async t=>{
  const http=t.mock.method(globalThis,'fetch',()=>{throw Error('Must not fetch');});
  for(const q of ['AB12',id]){
    const entry=new URLSearchParams({c:'manual',af_c_id:'42',ttclid:'extra',af_ip:'192.0.2.99',af_r:'https://example.test/'});
    if(q===id)entry.set('af_dp',q);
    const f=fastEntry(()=>({textContent:JSON.stringify(card)}),{lookup:'/never'},entry,{},cfg.source,
      (card,q,s,o)=>pinnedRoute(card,q,s,o,perf('192.0.2.5')));
    const initial=f.take(q,'Search');
    const {item}=await f.lookup(q,'Search',null,initial);
    const url=new URL(directTTLink(item,'Search',cfg,entry,'Android 14',f.viewer,123).target_url);
    assert.equal(url.hostname,'dramawave.onelink.me');
    const p=url.searchParams;
    assert.equal(p.get('af_ip'),'192.0.2.5');
    assert.equal(p.get('af_sub3'),p.get('af_ip'));
    assert.equal(p.get('c'),q===id?'manual':'A+B');
    assert.equal(p.get('af_c_id'),q===id?'42':'0001');
    assert.equal(p.get('ttclid'),'extra');
    assert.equal(p.get('af_r'),null);
    assert.equal(p.get('af_dp'),p.get('deep_link_value'));
    assert.match(p.get('af_dp'),/exampleId7/);
    assert.equal(f.take(q,'Search'),null);
  }
  assert.equal(http.mock.callCount(),0);
});
