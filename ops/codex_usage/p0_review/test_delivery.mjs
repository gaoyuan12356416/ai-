import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {validate,message} from './deliver.mjs';

test('binding rejects another app, recipient or group',()=>{
 const cfg={appId:'app',appSecret:'fixture'},p={openId:'ou_example'};
 const pin=createHash('sha256').update(cfg.appId+'|'+p.openId).digest('hex');
 assert.equal(validate(cfg,p,pin),p.openId);
 assert.throws(()=>validate(cfg,{openId:'ou_changed'},pin));
 assert.throws(()=>validate({...cfg,appId:'different'},p,pin));
 assert.throws(()=>validate(cfg,{openId:'oc_example'},pin));
});
test('only private production card payloads, never rehearsal',()=>{
 const header={title:{content:'CPU Codex ｜72 小时额度与业务对比'}};
 const body={header,elements:[{tag:'markdown',content:'summary'}]};
 const a=message('ou_test',body,'uuid');
 assert.equal(a.params.receive_id_type,'open_id');
 assert.equal(a.data.receive_id,'ou_test');
 assert.equal(a.data.uuid,'uuid');
 assert.throws(()=>message('oc_test',body,'uuid'));
 header.title.content='演练';
 assert.throws(()=>message('ou_test',body,'uuid'));
});