import {test} from 'node:test';
import assert from 'node:assert/strict';
import {once} from 'node:events';
import {preview} from './live-preview.mjs';

const source='https://www.dramawavew2a.com/ads/0/1/view';
const title='exampleA';
const sdk='https://cdn.usrgrow.com/js/fb_tt_drama_campaign.js?p=SAMPLE_PIXEL&pev=&r=2';
const value=(url,k)=>new URL(url).searchParams.get(k);
function fixture(url,opts){
  assert.equal(url.origin+url.pathname,source);
  assert.equal(opts.headers.Cookie,undefined);
  for(const key of ['pid','af_r','deep_link_value','url']) assert.equal(url.searchParams.has(key),false);
  const q=url.searchParams;
  const id=q.get('af_dp')==='exampleB'?'exampleB':title;
  const row={
    d:1, l:'https://dramawave.onelink.me/demo?is_retargeting=true',dl:'dramawave://dramawave.app?redirect='+encodeURIComponent('/detail?id='+id),
    sub3:'192.0.2.9',sub5:0,aip:true,pid:'source_owner',stid:1,
    c:q.get('c')||'',c_id:q.get('af_c_id')||'',ad:q.get('af_ad'),adset:q.get('af_adset'),
    ad_id:q.get('af_ad_id'),ads_id:q.get('af_adset_id'),cl:q.get('af_channel')
  };
  return new Response('<script>let link='+JSON.stringify([row]).replaceAll('<','\\u003c')+'</script><script async src="'+sdk+'"></script>');
}
test('request-bound OneLink preview',async t=>{
  const server=preview(source,fixture).listen(0,'127.0.0.1');
  await once(server,'listening');
  t.after(()=>server.close());
  const call=path=>fetch('http://127.0.0.1:'+server.address().port+path,{
    redirect:'manual',headers:{'X-Real-IP':'192.0.2.45','User-Agent':'Example Device',Cookie:'_fbp=testCookie; unrelated=not_for_origin'}
  });
  for(const id of [title,'exampleB']){
    const query=new URLSearchParams({af_dp:id,c:'中文 + A&B',af_c_id:'003',af_adset_id:'04',af_ad_id:'05',
      af_adset:'set #1',af_ad:'Name &+!',af_channel:'TT',ttclid:'click_1',deep_link_sub2:'x y',
      af_r:'https://invalid.example/',deep_link_value:'overwrite',pid:'ignored'});
    const response=await call('/go?'+query);
    assert.equal(response.status,302);
    const loc=response.headers.get('location');
    assert.equal(value(loc,'pid'),'source_owner');
    for(const key of ['c','af_c_id','af_adset_id','af_ad_id','af_adset','af_ad','af_channel','ttclid','deep_link_sub2']){
      assert.equal(value(loc,key),query.get(key));
    }
    assert.equal(value(loc,'af_sub1'),'testCookie');
    assert.equal(value(loc,'af_ip'),'192.0.2.45');
    assert.equal(value(loc,'af_ua'),'Example Device');
    assert.equal(value(loc,'af_dp'),value(loc,'deep_link_value'));
    assert.equal(value(loc,'af_r'),null);
    const deep=new URL(value(value(loc,'deep_link_value'),'redirect'),'https://dramawave.app');
    for(const [k,v] of Object.entries({id,c:query.get('c'),pixel_id:'SAMPLE_PIXEL',campaign_id:'003',adset_id:'04',ad_id:'05'})){
      assert.equal(deep.searchParams.get(k),v);
    }
    query.set('af_ad','</script><script>alert(0)</script>');
    const html=await call('/web?'+query);
    const body=await html.text();
    assert.equal(html.status,200);
    assert.match(body,/window\.location\.replace\(target\)/);
    assert.ok(body.includes(id));
    assert.doesNotMatch(body,/<script>alert|fetch\(|<script async|not_for_origin/);
  }
  for(const path of ['/web','/go']){
    assert.equal((await call(path+'?af_dp=missingTitle')).status,404);
    assert.equal((await call(path+'?af_dp=A&af_dp=B')).status,400);
  }
  const bare=await call('/go');
  assert.equal(value(bare.headers.get('location'),'c'),'');
  assert.equal((await call('/other')).status,404);
});
