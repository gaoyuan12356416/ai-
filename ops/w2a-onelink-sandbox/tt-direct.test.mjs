import {test} from 'node:test';
import assert from 'node:assert/strict';
import {directTTLink,presetTT} from './tt-direct.mjs';
import {ttSettings} from './tt-build.mjs';

const id='sampleID42';
const source='https://www.dramawavew2a.com/ads/90/77/view';
const sample={dl:'dramawave://dramawave.app?redirect='+encodeURIComponent('/detail?id='+id),
  l:'https://dramawave.onelink.me/example?is_retargeting=true&af_click_lookback=7d',
  stid:'77',sub5:'90',tp:0,gld:'0_0_0',pid:'trusted',aip:true,lb:'7d',sub3:'example_private',c:'discard'};
const html='<script>let link='+JSON.stringify([sample])+'</script><script src="https://cdn.usrgrow.com/js/fb_tt_drama_campaign.js?p=demo_pixel&pev="></script>';
const config=ttSettings(source,html,id);
const userAgent='Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X)';
const item=(channel='Search')=>({content_id:id,query_type:channel==='TT'?'code':'content_id',
  target_url:source+'?af_dp='+id+'&af_channel='+channel+'&c=TTpost&af_c_id=0001&af_adset=Test%20Group&af_adset_id=002&af_ad=AB%2BC&af_ad_id=003'});
const render=(current,query='',src='Search',ua=userAgent)=>
  new URL(directTTLink(current,src,config,new URLSearchParams(query),ua,'192.0.2.9',1234567890123).target_url);
const detail=url=>new URL(new URL(url.searchParams.get('af_dp')).searchParams.get('redirect'),'https://dramawave.app').searchParams;

test('Only the approved OneLink template and site settings survive config extraction',()=>{
  assert.equal(config.row.sub3,undefined);
  assert.equal(config.row.c,undefined);
  assert.throws(()=>ttSettings(source,html,'anotherID0'));
  assert.throws(()=>ttSettings(source,html.replace('onelink.me','example.org'),id));
  assert.throws(()=>ttSettings(source,html.replace('7d','7d&af_r=other'),id));
  assert.throws(()=>ttSettings(source,html.replace('90','91'),id));
});
for (const channel of ['TT','Search','Featured']) {
  test('Preserves '+channel+' and encodes the same drama inside both deep links',()=>{
    const src=channel==='TT'?'Search':channel;
    const link=render(item(channel),'c=override&af_c_id=002&pid=evil&af_siteid=11&af_r=redirect&deep_link_value=other',src);
    const p=link.searchParams;
    assert.equal(link.origin+link.pathname,'https://dramawave.onelink.me/example');
    for(const [k,v] of Object.entries({c:'TTpost',af_ad:'AB+C',af_c_id:'0001',af_channel:channel,
      af_siteid:'77',af_sub5:'90',pid:'trusted',af_model:'iphone',af_os_version:'17.2',af_ip:'192.0.2.9'})) assert.equal(p.get(k),v);
    assert.equal(p.has('af_r'),false);
    assert.equal(p.get('af_dp'),p.get('deep_link_value'));
    for(const [k,v] of Object.entries({id,channel,campaign_id:'0001',adset_id:'002',ad_id:'003',af_site_id:'77',af_sub5:'90',pixel_id:'demo_pixel'})) assert.equal(detail(link).get(k),v);
  });
}
test('Manual campaign applies only to the requested CID, never a frozen code or a different card',()=>{
  const q=new URLSearchParams({af_dp:id,c:'A + B & 春',af_c_id:'00032',af_ad_id:'011',af_adset_id:'092',af_channel:'TT',deep_link_sub1:'ep-3',ttclid:'test'});
  const manual=render(item(),q,'Search','Mozilla/5.0 (Linux; Android 14; Pixel 7 Build/xxx; wv)');
  assert.equal(manual.searchParams.get('c'),q.get('c'));
  assert.equal(manual.searchParams.get('deep_link_sub1'),'ep-3');
  assert.equal(manual.searchParams.get('af_model'),'Pixel 7');
  assert.equal(detail(manual).get('campaign_id'),'00032');
  assert.equal(detail(manual).get('ad_id'),'011');
  assert.equal(detail(manual).get('adset_id'),'092');
  assert.equal(detail(manual).get('channel'),'TT');
  assert.equal(render(item('TT'),q).searchParams.get('c'),'TTpost');
  assert.equal(render(item('Featured'),q,'Featured').searchParams.get('c'),'TTpost');
  q.set('af_dp','anotherID0');
  assert.equal(render(item(),q).searchParams.get('c'),'TTpost');
});
test('Reject bad destinations, mismatched route IDs and channels',()=>{
  const good=item();
  for(const url of [good.target_url.replace('www.','alt.'),good.target_url.replace(id,'anotherID0'),
    good.target_url+'&af_dp='+id,good.target_url.replace('Search','Featured')]) {
    assert.throws(()=>render({...good,target_url:url}));
  }
});
test('Pre-filled test case is unambiguous and never an arbitrary URL',()=>{
  const check=q=>presetTT(new URLSearchParams(q));
  assert.equal(check('code=b01z'),'B01Z');
  assert.equal(check('af_dp='+id),id);
  assert.equal(check(''), '');
  for(const q of ['af_dp=bad','af_dp='+id+'&code=1234','af_dp='+id+'&af_dp='+id,'af_dp=https://example.net/']) assert.equal(check(q),null);
});
