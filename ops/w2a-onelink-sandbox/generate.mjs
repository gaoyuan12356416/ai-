import {readFileSync, writeFileSync, mkdirSync} from 'node:fs';
import {join} from 'node:path';
import assert from 'node:assert/strict';
import {redirectFromW2A} from './OneLink-302.mjs';

// Generate two exact nginx locations for one approved test title. No arbitrary target parameter.
const [input, out] = process.argv.slice(2);
const config = JSON.parse(readFileSync(input, 'utf8'));
const {key, l, dl, lb, title, pid, content} = config;
assert.match(key, /^dw-[a-f0-9]{8}$/);
assert.match(pid, /^ai_[a-z0-9_]+_test$/);
assert.match(content, /^[a-zA-Z0-9_-]+$/);
assert.equal(new URL(dl).searchParams.get('redirect'), '/detail?id=' + content);
const makeData = arm => ({
  title, sdk:'fb_tt_drama_campaign',
  landing:{Type:2,PageInfo:1,PixelId:'',PageEvent:'',Id:0},
  apps:[{AppId:'test'}],
  linkes:[{
    l, dl, lb, pid, d:'test', tp:0, aip:false, c:'ai_onelink_test_'+arm,
    c_id:'0', ad:'', ad_id:'0', adset:'', ads_id:'0', stid:'0', gld:'0_0_0',
    cl:'AI_test', sub1:'',sub2:'',sub3:'',sub4:''
  }]
});
const headers = {};
let status;
redirectFromW2A({method:'GET',url:'/',headers:{}}, {
  setHeader(k,v) { headers[k]=v; }, writeHead(s) { status=s; }, end() {}
},makeData('302'));
assert.equal(status,302);
const target=new URL(headers.Location);
const app=new URL(target.searchParams.get('deep_link_value'));
const stamp=new URL(app.searchParams.get('redirect'),'https://dramawave.app').searchParams.get('timestamp');
assert.match(stamp,/^\d{13}$/);
assert.equal(target.href.split(stamp).length,3);
assert.doesNotMatch(target.href,/["$\x00-\x20\\]/);
const loc = target.href.replaceAll(stamp,'${w2a_demo_ms}');
const attrs = [
  '    if ($host != ai.yingliangads.com) { return 404; }',
  '    if ($request_method !~ ^(GET|HEAD)$) { return 405; }',
  '    add_header Cache-Control "private, no-store" always;',
  '    add_header Referrer-Policy "no-referrer" always;',
  '    add_header X-Robots-Tag "noindex, nofollow" always;'
].join('\n');
const nginx = [
  'location = /'+key+'/go {',
  attrs,
  '    set $w2a_demo_ms "";',
  '    if ($msec ~ "^([0-9]+)[.]([0-9]+)$") { set $w2a_demo_ms "$1$2"; }',
  '    return 302 "'+loc+'";',
  '}',
  'location = /'+key+'/web {',
  attrs,
  '    default_type text/html;',
  '    charset utf-8;',
  '    alias /usr/share/nginx/w2a-onelink-sandbox/'+key+'/index.html;',
  '}', ''
].join('\n');
mkdirSync(out,{recursive:true});
writeFileSync(join(out,'sandbox.conf'),nginx);
writeFileSync(join(out,'web.json'),JSON.stringify(makeData('html')));
