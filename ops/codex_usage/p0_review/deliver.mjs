// One app, one enrolled private recipient, one immutable message key.
import fs from 'node:fs';
import crypto from 'node:crypto';
import path from 'node:path';
import {createRequire} from 'node:module';
import {pathToFileURL} from 'node:url';

export function validate(config, pilot, binding) {
  const id=pilot.openId;
  if(typeof config.appId!=='string' || !config.appSecret ||
     !/^ou_[a-zA-Z0-9]+$/.test(id||'') ||
     crypto.createHash('sha256').update(config.appId+'|'+id).digest('hex')!==binding.trim())
    throw Error('recipient_changed');
  return id;
}
export function message(id,card,uuid) {
  if(!/^ou_[a-zA-Z0-9]+$/.test(id) || !uuid || !Array.isArray(card.elements) ||
    card.header?.title?.content!=='CPU Codex ｜72 小时额度与业务对比' ||
    !card.elements.length || !card.elements.every(el=>el.tag==='markdown'&&typeof el.content==='string'))
    throw Error('invalid_message');
  return {params:{receive_id_type:'open_id'},data:{receive_id:id,msg_type:'interactive',content:JSON.stringify(card),uuid}};
}
async function main(){
  const base='/root/.codex/plugins/feishu';
  const read=p=>JSON.parse(fs.readFileSync(path.join(base,p),'utf8'));
  const config=read('config.json');
  const id=validate(config,read('private-pilot.json'),fs.readFileSync('data/destination.sha256','utf8'));
  const sdk=createRequire(path.join(base,'package.json'))('@larksuiteoapi/node-sdk');
  const silent={trace(){},debug(){},info(){},warn(){},error(){},fatal(){}};
  const client=new sdk.Client({appId:config.appId,appSecret:config.appSecret,logger:silent});
  if(typeof client.im.v1.message.create!=='function')throw Error('sdk_unavailable');
  const output=x=>process.stdout.write(JSON.stringify(x)+'\n');
  const action=process.argv[2];
  if(action==='probe'){
    const r=await client.contact.v3.user.get({path:{user_id:id},params:{user_id_type:'open_id'}});
    if(r.code!==0 || r.data?.user?.open_id!==id)throw Error('check_failed');
    output({result:'reachable',type:'open_id'});return;
  }
  if(action!=='send'||Date.now()<Date.parse('2026-12-31T12:40:00+08:00'))throw Error('early');
  const state=JSON.parse(fs.readFileSync('state/delivery.json','utf8'));
  const body=fs.readFileSync('state/report.json');
  if(state.status!=='sending'||state.uuid!==process.argv[3]||
     crypto.createHash('sha256').update(body).digest('hex')!==state.sha256)throw Error('receipt_changed');
  const payload=message(id,JSON.parse(body),state.uuid);
  let r;
  try{r=await client.im.v1.message.create(payload);}
  catch(err){
    const data=err?.response?.data;
    if (err?.response?.status>=400 && err.response.status<500 && Number.isInteger(data?.code) && data.code>0){
      output({result:'rejected',code:data.code});return;
    }
    output({result:'unknown'});return;
  }
  const mid=r?.data?.message_id;
  if(r?.code===0 && typeof mid==='string' && mid.length>0){
    output({result:'sent',message_id:mid});
  } else if(Number.isInteger(r?.code)&&r.code>0)output({result:'rejected',code:r.code});
  else output({result:'unknown'});
}
if(process.argv[1] && import.meta.url===pathToFileURL(path.resolve(process.argv[1])).href)
  main().catch(()=>{process.stdout.write(JSON.stringify({result:'not_started'})+'\n');process.exitCode=1;});
