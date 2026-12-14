"""Production EdgeOne steps: prepare, logging, DNS switch and DNS rollback."""
import argparse
import json
import os
from pathlib import Path
import time
from cloud import call, HOST, ROOT, ZONE


def save(name, value):
    ROOT.mkdir(parents=True,exist_ok=True)
    p=ROOT/name
    p.write_text(json.dumps(value,ensure_ascii=False,indent=2))
    os.chmod(p,0o600)


def snapshot():
    return dict(settings=call('DescribeL7AccSetting',{'ZoneId':ZONE}),
                rules=call('DescribeL7AccRules',{'ZoneId':ZONE}),
                domains=call('DescribeAccelerationDomains',{'ZoneId':ZONE}),
                dns=call('DescribeRecord',{'Domain':'yingliangads.com','RecordId':2279687298},'dnspod'))


def prepare():
    before=snapshot()
    if not (ROOT/'cloud-before.json').exists():
        save('cloud-before.json',before)
    assert before['dns']['RecordInfo']['Value']=='43.166.187.96', 'DNS already changed; inspect before proceeding'
    call('ModifyL7AccSetting',{'ZoneId':ZONE,'ZoneConfig':{
        'Cache':{'NoCache':{'Switch':'on'}}, 'SmartRouting':{'Switch':'on'},
        'OfflineCache':{'Switch':'off'}, 'QUIC':{'Switch':'off'},
        'WebSocket':{'Switch':'on','Timeout':300}}})
    for original in before['rules']['Rules']:
        rule={k:v for k,v in original.items() if k in ('RuleId','RuleName','Status','Branches')}
        rule['RuleName']=rule['RuleName'].replace('TT comparison','TT production')
        condition=rule['Branches'][0]['Condition']
        if '/api/public/tt-discovery/search' in condition:
            if '${http.request.full_uri}' not in condition:
                condition += " and ${http.request.full_uri} matches '[?&]v=[a-f0-9]{24}(&|$)'"
        rule['Branches'][0]['Condition']=condition
        call('ModifyL7AccRule',{'ZoneId':ZONE,'Rule':rule})
    if not any(r['RuleName']=='AI origin response timeout' for r in before['rules']['Rules']):
        call('CreateL7AccRules',{'ZoneId':ZONE,'Rules':[{
            'RuleName':'AI origin response timeout','Status':'enable','Branches':[{
                'Condition':"${http.request.host} in ['ai.yingliangads.com']",
                'Actions':[{'Name':'HTTPUpstreamTimeout','HTTPUpstreamTimeoutParameters':{'ResponseTimeout':600}}]}]}]})
    call('ModifyAccelerationDomainStatuses',{'ZoneId':ZONE,'DomainNames':[HOST],'Status':'online'})
    after=snapshot()
    save('cloud-prepared.json',after)
    print(json.dumps(dict(stage='prepared',dns_changed=False,smart_routing=True,quic=False,
                          rules=len(after['rules']['Rules']))))


def logging():
    existing=call('DescribeRealtimeLogDeliveryTasks',{'ZoneId':ZONE})
    matches=[t for t in existing.get('RealtimeLogDeliveryTasks',[]) if t.get('TaskName')=='tt-pages-production']
    if matches:
        print(json.dumps(dict(stage='logging_exists',task_id=matches[0].get('TaskId'))))
        return
    private=json.loads(Path('/mnt/data-disk/tt-landing-analytics/edgeone-private.json').read_text())
    params={'ZoneId':ZONE,'Area':'overseas','LogType':'l7-access-logs','TaskName':'tt-pages-production',
            'TaskType':'custom_endpoint','EntityList':[HOST],'Sample':1000,
            'Fields':['RequestID','ClientIP','RequestTime','RequestHost','RequestMethod','RequestUrl',
                      'RequestUrlQueryString','RequestReferer','RequestUA','EdgeResponseStatusCode',
                      'EdgeResponseBodyBytes','EdgeResponseBytes','EdgeCacheStatus','EdgeFunctionSubrequest'],
            'CustomEndpoint':{'Url':'https://gy.g2flow.com/__edgeone_log_ingest','Protocol':'https',
                              'AccessId':private['access_id'],'AccessKey':private['access_key'],'CompressType':'gzip'}}
    result=call('CreateRealtimeLogDeliveryTask',params)
    save('logging-created.json',result)
    print(json.dumps(dict(stage='logging_created',task_id=result['TaskId'],request_id=result['RequestId'])))


def dns(rollback=False):
    info=call('DescribeRecord',{'Domain':'yingliangads.com','RecordId':2279687298},'dnspod')['RecordInfo']
    assert info['SubDomain']=='ai' and info['RecordLineId']=='0'
    old='ai.yingliangads.com.eo.dnse0.com' if rollback else '43.166.187.96'
    target='43.166.187.96' if rollback else 'ai.yingliangads.com.eo.dnse0.com'
    current=info['Value'].rstrip('.')
    if current==target:
        print(json.dumps(dict(stage='dns_already_set',value=target)))
        return
    assert current==old
    if not rollback:
        domain=call('DescribeAccelerationDomains',{'ZoneId':ZONE})['AccelerationDomains'][0]
        assert domain['DomainName']==HOST and domain['DomainStatus']=='online'
        assert domain['OriginDetail']['Origin']=='43.166.187.96'
        assert domain['Certificate']['List'][0]['Status']=='deployed'
    result=call('ModifyRecord',{'Domain':'yingliangads.com','RecordId':2279687298,'SubDomain':'ai',
                'RecordType':'A' if rollback else 'CNAME','RecordLine':'默认','Value':target,'TTL':600},'dnspod')
    save('dns-rollback-attempt.json' if rollback else 'dns-cutover-attempt.json',dict(receipt=result,unix=time.time()))
    after=call('DescribeRecord',{'Domain':'yingliangads.com','RecordId':2279687298},'dnspod')
    assert after['RecordInfo']['Value'].rstrip('.')==target
    save('dns-rollback.json' if rollback else 'dns-cutover.json',dict(receipt=result,readback=after,unix=time.time()))
    print(json.dumps(dict(stage='dns_rollback' if rollback else 'dns_cutover',value=target,request_id=result['RequestId'])))


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('action',choices=['prepare','logging','dns','dns-rollback','snapshot'])
    args=p.parse_args()
    if args.action=='dns-rollback':
        dns(True)
    elif args.action=='snapshot':
        save('cloud-current.json',snapshot())
        print('Cloud snapshot saved privately')
    else:
        globals()[args.action]()
